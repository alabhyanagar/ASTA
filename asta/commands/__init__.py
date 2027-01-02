"""CLI command handlers for ASTA."""

from asta.commands.ai import sta_ai
from asta.commands.approve import sta_approve
from asta.commands.baseline import sta_baseline
from asta.commands.cancel import sta_cancel
from asta.commands.cases import sta_cases
from asta.commands.codegen import sta_codegen
from asta.commands.defects import sta_defects
from asta.commands.diff import sta_diff
from asta.commands.doctor import sta_doctor
from asta.commands.draft import sta_draft
from asta.commands.explore import sta_explore
from asta.commands.fix import sta_fix
from asta.commands.heal import sta_heal
from asta.commands.inspect import sta_inspect
from asta.commands.mcp import sta_mcp
from asta.commands.mocks import sta_mocks
from asta.commands.plan import sta_plan
from asta.commands.project_add import project_add
from asta.commands.project_lifecycle import (
    project_archive,
    project_delete,
    project_list,
    project_update,
)
from asta.commands.publish import sta_publish
from asta.commands.report import sta_report
from asta.commands.rerun import sta_rerun
from asta.commands.retest import sta_retest
from asta.commands.run import sta_run
from asta.commands.serve import sta_serve
from asta.commands.status import sta_status
from asta.commands.suggest import sta_suggest
from asta.commands.test import sta_init, sta_test
from asta.commands.understand import sta_understand, sta_usecases

__all__ = [
    "project_add",
    "project_list",
    "project_update",
    "project_archive",
    "project_delete",
    "sta_inspect",
    "sta_plan",
    "sta_approve",
    "sta_run",
    "sta_status",
    "sta_cancel",
    "sta_publish",
    "sta_rerun",
    "sta_report",
    "sta_serve",
    "sta_test",
    "sta_init",
    "sta_suggest",
    "sta_draft",
    "sta_explore",
    "sta_fix",
    "sta_heal",
    "sta_diff",
    "sta_ai",
    "sta_baseline",
    "sta_mcp",
    "sta_understand",
    "sta_usecases",
    "sta_cases",
    "sta_codegen",
    "sta_defects",
    "sta_retest",
    "sta_mocks",
    "sta_doctor",
]
