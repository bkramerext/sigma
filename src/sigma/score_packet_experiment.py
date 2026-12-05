"""Read-only score-input experiment; not a scoring protocol or provider entrypoint."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

PROTOCOL = "sigma-score-packet-experiment-full-pages-1"
PDF_PAGE_BYTES = 80_000
PACKET_BYTES = 180_000
RECEIPT_ENCODED_LIMIT = 500_000


def _encoded(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def extract_full_pages(pdf: bytes) -> list[dict[str, Any]]:
    """Extract contiguous page text; never claim to inspect rendered pixels."""
    import pypdfium2

    document = pypdfium2.PdfDocument(pdf)
    rows: list[dict[str, Any]] = []
    try:
        for index in range(len(document)):
            page = document[index]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range()
                finally:
                    textpage.close()
                rows.append(
                    {
                        "page": index + 1,
                        "text": text,
                        "width": round(page.get_width()),
                        "height": round(page.get_height()),
                    }
                )
            finally:
                page.close()
    finally:
        document.close()
    return rows


def _coverage(full: list[dict[str, Any]], selected: list[dict[str, Any]]) -> dict[str, Any]:
    retained = {row["page"]: row["text"] for row in selected}
    pages = [
        {
            "page": row["page"],
            "original_chars": len(row["text"]),
            "retained_chars": len(retained.get(row["page"], "")),
            "included": row["page"] in retained,
        }
        for row in full
    ]
    original = sum(row["original_chars"] for row in pages)
    kept = sum(row["retained_chars"] for row in pages)
    return {
        "original_chars": original,
        "retained_chars": kept,
        "omitted_chars": original - kept,
        "omitted_pages": len(full) - len(selected),
        "truncated_pages": sum(
            row["included"] and row["retained_chars"] < row["original_chars"] for row in pages
        ),
        "textless_pages": sum(not row["text"].strip() for row in full),
        "pages": pages,
    }


def _receipt_facts_estimate(packet: dict[str, Any]) -> int:
    # v4 locator-facts analogue only; judgment, digests and envelope are excluded.
    facts = {
        key: packet[key]
        for key in (
            "snapshot_sha256",
            "commissioned_intent",
            "pdf",
            "guidance_status",
            "domain_guidance_delivery",
            "editorial_guide_lineage",
            "initial_sampling_limits",
            "evaluation_budget_omissions",
        )
        if key in packet
    }
    facts["saved_research_evidence_sampled"] = bool(packet.get("saved_research_evidence_sampled"))
    return 4 * ((len(_encoded(facts)) + 2) // 3)


def compare_packets(
    legacy: dict[str, Any],
    full: list[dict[str, Any]],
    *,
    page_bytes: int = PDF_PAGE_BYTES,
    packet_bytes: int = PACKET_BYTES,
) -> dict[str, Any]:
    """Replace only the PDF page rows in a copied, already fitted v4 packet.

    The experiment refuses to drop any of the legacy packet's other evidence.
    Whole contiguous pages are preferred; omitted pages are explicit. It does
    not recover evidence that was already omitted from the supplied v4 packet.
    """
    if not 2 <= page_bytes <= PDF_PAGE_BYTES or not 2 <= packet_bytes <= PACKET_BYTES:
        raise ValueError("Invalid experimental byte budget")
    pdf = legacy["pdf"]
    count = pdf["page_count"]
    if type(count) is not int or count < 1 or len(full) != count:
        raise ValueError("Full page inventory does not match the legacy PDF")
    for index, row in enumerate(full, 1):
        if row["page"] != index or not isinstance(row["text"], str):
            raise ValueError("Expected complete, ordered page extraction")
    legacy_pages = pdf["pages"]
    seen: set[int] = set()
    for row in legacy_pages:
        number = row["page"]
        if type(number) is not int or not 1 <= number <= count or number in seen:
            raise ValueError("Invalid legacy page locator")
        seen.add(number)
        original = full[number - 1]
        if (
            row["text"] != original["text"][:2400]
            or row["width"] != original["width"]
            or row["height"] != original["height"]
        ):
            raise ValueError("Legacy page does not match full extraction")

    candidate = deepcopy(legacy)
    candidate["experimental_protocol"] = PROTOCOL
    target = candidate["pdf"]
    if count <= 24:
        indices = set(range(count))
    else:
        indices = (
            set(range(8))
            | set(range(max(8, count // 2 - 4), min(count, count // 2 + 4)))
            | set(range(count - 8, count))
        )
    omissions = candidate.setdefault("evaluation_budget_omissions", {})

    def select(rows: list[dict[str, Any]]) -> None:
        target["pages"] = rows
        target["additional_pages_omitted"] = count - len(rows)
        if len(rows) < len(indices):
            omissions["pdf.pages"] = len(indices) - len(rows)
        else:
            omissions.pop("pdf.pages", None)

    select([])
    if len(_encoded(candidate)) > packet_bytes:
        raise ValueError("Reserved non-page context exceeds experimental packet budget")
    # When not all candidate pages fit, preserve beginning, middle and end.
    priority = sorted(indices, key=lambda i: (min(i, count - 1 - i, abs(i - count // 2)), i))
    for index in priority:
        row = {**full[index], "truncated": False}
        trial = sorted([*target["pages"], row], key=lambda item: item["page"])
        if len(_encoded(trial)) > page_bytes:
            continue
        old = target["pages"]
        select(trial)
        if len(_encoded(candidate)) > packet_bytes:
            select(old)

    def report(packet: dict[str, Any]) -> dict[str, Any]:
        data = _encoded(packet)
        rows = packet["pdf"]["pages"]
        estimate = _receipt_facts_estimate(packet)
        return {
            **_coverage(full, rows),
            "packet_bytes": len(data),
            "page_row_bytes": len(_encoded(rows)),
            "packet_sha256": hashlib.sha256(data).hexdigest(),
            "receipt_facts_base64_bytes_estimate": estimate,
            "receipt_facts_headroom_estimate": RECEIPT_ENCODED_LIMIT - estimate,
        }

    selected_pages = {row["page"] for row in target["pages"]}
    lost_pages = [row for row in legacy_pages if row["page"] not in selected_pages]
    return {
        "experimental_protocol": PROTOCOL,
        "visual_inspection": "not_performed",
        "lost_legacy_pages": sorted(row["page"] for row in lost_pages),
        "lost_legacy_chars": sum(len(row["text"]) for row in lost_pages),
        "legacy": report(legacy),
        "candidate": report(candidate),
        "candidate_packet": candidate,
    }
