"""Prompts: ready-made requests a user picks from the app's menu. The text becomes the user's message."""

from mcp.server import MCPServer

from freightlens_mcp.context import AppContext


def explain_discrepancies(document_id: str) -> str:
    """Explain an invoice's differences from its quote in plain English, for the person who pays it."""
    return (
        f"Run reconcile_invoice on document {document_id}. Then explain each discrepancy in plain "
        "English for an accounts-payable clerk: what was quoted, what was invoiced, and the difference. "
        "Quote amounts exactly as given in their 'display' fields; do not calculate anything yourself. "
        "If the outcome is not 'reconciled', explain its meaning instead. "
        "End with the questions to ask the carrier."
    )


def register(mcp: MCPServer[AppContext]) -> None:
    mcp.prompt(title="Explain invoice discrepancies")(explain_discrepancies)
