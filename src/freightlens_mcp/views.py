"""What the MCP tools return: small, typed views of FreightLens API responses.

The API returns everything a web page needs. A model needs less, and it must never do arithmetic, so these
views keep the useful fields and add money already formatted by code ("USD 4,195.00"). The integer amount in
minor units (cents) is kept as well, so nothing is lost.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

JSONObject = dict[str, Any]

# What each reconcile outcome means, written once in code so the model explains it the same way every time.
# The cases come from FreightLens's quote matching (pipeline/reconcile.py and services/results.py).
RECONCILE_MEANINGS = {
    "reconciled": "The invoice was compared with its quote. Differences are listed as discrepancies.",
    "reference_not_found": "The invoice cites a quote that is not in FreightLens, so it was not compared.",
    "ambiguous": "More than one quote could match this invoice. A person must choose; nothing is guessed.",
    "no_candidate": "No quote on the same route and equipment, issued before the invoice, was found.",
    "route_unknown": "The invoice's route, equipment or date could not be read, so no quote was matched.",
    "unreadable_amount": "An amount on the invoice or its quote could not be read, so nothing was compared.",
}


class Money(BaseModel):
    minor: int = Field(description="Amount in minor units (cents): 419500 means 4,195.00.")
    currency: str | None
    display: str = Field(description="Formatted by code, e.g. 'USD 4,195.00'. Quote it; never recompute it.")


class DocumentSummary(BaseModel):
    id: str
    filename: str
    doc_type: str = Field(description="quote, invoice or rate_sheet; 'unknown' until it has been read.")
    status: str = Field(description="uploaded, processing, needs_review, processed, rejected or failed.")
    created_at: str


class DocumentList(BaseModel):
    count: int
    documents: list[DocumentSummary]


class Charge(BaseModel):
    code: str = Field(description="Canonical charge code; OTHER when the printed label was not recognised.")
    label: str = Field(description="The label exactly as printed.")
    amount: Money | None = Field(description="None when the amount could not be read.")


class Discrepancy(BaseModel):
    type: str = Field(
        description="OVERCHARGE, UNDERCHARGE, UNQUOTED_CHARGE, MISSING_CHARGE, CURRENCY_MISMATCH, "
        "EXPIRED_QUOTE or ARITHMETIC_ERROR."
    )
    charge: str | None
    quoted: Money | None
    invoiced: Money | None
    variance: Money | None = Field(description="Invoiced minus quoted. Positive: the payer is charged more.")
    note: str


class Reconciliation(BaseModel):
    status: str = Field(description="clean or has_discrepancies.")
    quote_document_id: str
    match_method: str = Field(
        description="How FreightLens chose the quote: 'reference' (the invoice cites it) or 'route' "
        "(no reference, so the only quote on the same route and equipment, issued before the invoice)."
    )
    total_variance: Money | None
    discrepancies: list[Discrepancy]


class DocumentView(BaseModel):
    id: str
    filename: str
    doc_type: str
    status: str
    needs_human_review: bool
    reference: str | None = None
    quote_reference: str | None = None
    doc_date: str | None = None
    valid_until: str | None = None
    route: str | None = Field(default=None, description="Origin to destination, e.g. 'CNSHA -> DEHAM'.")
    equipment: str | None = None
    printed_total: Money | None = Field(default=None, description="The total as printed on the document.")
    charges: list[Charge] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list, description="Problems found by FreightLens's validation.")
    reconciliation: Reconciliation | None = None


class ReconcileResult(BaseModel):
    outcome: str
    meaning: str
    reconciliation: Reconciliation | None = None


def format_money(minor: int, currency: str | None) -> str:
    """419500, 'USD' -> 'USD 4,195.00'. Two decimal places, the same assumption FreightLens makes."""
    sign = "-" if minor < 0 else ""
    units, cents = divmod(abs(minor), 100)
    amount = f"{sign}{units:,}.{cents:02d}"
    return f"{currency} {amount}" if currency else amount


def money(minor: int | None, currency: str | None) -> Money | None:
    if minor is None:
        return None
    return Money(minor=minor, currency=currency, display=format_money(minor, currency))


def document_list(items: list[JSONObject]) -> DocumentList:
    documents = [
        DocumentSummary(
            id=str(item["id"]),
            filename=item["filename"],
            doc_type=item["doc_type"],
            status=item["status"],
            created_at=str(item["created_at"]),
        )
        for item in items
    ]
    return DocumentList(count=len(documents), documents=documents)


def document_view(data: JSONObject) -> DocumentView:
    view = DocumentView(
        id=str(data["id"]),
        filename=data["filename"],
        doc_type=data["doc_type"],
        status=data["status"],
        needs_human_review=data["status"] == "needs_review",
    )
    extraction: JSONObject | None = data.get("extraction")
    if extraction is not None:
        currency = extraction.get("currency")
        origin, destination = extraction.get("origin"), extraction.get("destination")
        view.reference = extraction.get("reference")
        view.quote_reference = extraction.get("quote_reference")
        view.doc_date = extraction.get("doc_date")
        view.valid_until = extraction.get("valid_until")
        view.route = f"{origin} -> {destination}" if origin and destination else None
        view.equipment = extraction.get("equipment")
        view.printed_total = money(extraction.get("total_minor"), currency)
        view.charges = [
            Charge(code=c["code"], label=c["label"], amount=money(c.get("amount_minor"), currency))
            for c in extraction.get("charges", [])
        ]
        view.issues = [_issue_text(issue) for issue in extraction.get("issues", [])]
    if data.get("reconciliation") is not None:
        view.reconciliation = reconciliation(data["reconciliation"])
    return view


def reconciliation(data: JSONObject) -> Reconciliation:
    currency = data.get("currency")
    return Reconciliation(
        status=data["status"],
        quote_document_id=str(data["quote_document_id"]),
        match_method=data["match_method"],
        total_variance=money(data.get("total_variance_minor"), currency),
        discrepancies=[
            Discrepancy(
                type=d["type"],
                charge=d.get("label") or d.get("charge_code"),
                quoted=money(d.get("quoted_minor"), currency),
                invoiced=money(d.get("invoiced_minor"), currency),
                variance=money(d.get("variance_minor"), currency),
                note=d.get("note", ""),
            )
            for d in data.get("discrepancies", [])
        ],
    )


def _issue_text(issue: JSONObject) -> str:
    return f"{issue.get('severity', 'error')}: {issue.get('message', '')}"


def reconcile_result(outcome: str, document: DocumentView | None) -> ReconcileResult:
    meaning = RECONCILE_MEANINGS.get(outcome, f"FreightLens returned an unfamiliar outcome: {outcome}.")
    found = document.reconciliation if document is not None else None
    return ReconcileResult(outcome=outcome, meaning=meaning, reconciliation=found)
