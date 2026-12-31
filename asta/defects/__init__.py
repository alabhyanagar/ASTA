"""G4 defect reports: deterministic, case-linked, user-closed (§3.4)."""

from asta.defects.models import (
    Defect,
    DefectBundle,
    defect_signature_for_row,
)
from asta.defects.service import (
    case_report_payload,
    close_defect,
    export_defects_markdown,
    get_defect,
    list_defects,
    record_retest_result,
    render_defect_markdown,
    set_defect_severity,
    suggest_severity,
    sync_defects_for_run,
    sync_defects_from_report,
)
from asta.defects.storage import load_defects, save_defects

__all__ = [
    "Defect",
    "DefectBundle",
    "case_report_payload",
    "close_defect",
    "defect_signature_for_row",
    "export_defects_markdown",
    "get_defect",
    "list_defects",
    "load_defects",
    "record_retest_result",
    "render_defect_markdown",
    "save_defects",
    "set_defect_severity",
    "suggest_severity",
    "sync_defects_for_run",
    "sync_defects_from_report",
]
