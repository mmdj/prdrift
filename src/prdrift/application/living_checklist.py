"""Load the living requirements checklist of a registered document (PRD F-45, ADR-0010).

The steps around the pure builder in domain/checklist.py: the approved list of one version comes
from the SnapshotStore, the latest statuses from the RunHistory. "prdrift checklist" calls
load_checklist(); a PR check calls build_run_checklist() with the statuses it has just found, so
its comment shows this run before the run is stored.

The approved list is what a PR check of that version is sent (RequirementReview.checked): the
requirements in force, read anew ones with their accepted content, and lost ones. A version is
approved when a person decided on at least one of its requirements; a list where every one was
marked "not a requirement" is approved and empty. An accepted requirement whose quote is not in the
PRD is not in the list and does not make a version approved.
"""

from collections.abc import Sequence

from prdrift.application.run_history import RunHistory
from prdrift.application.snapshot_store import DocumentKey, DocumentReviewState, SnapshotStore
from prdrift.domain.checklist import Checklist, JudgedStatus, build_checklist
from prdrift.domain.models import Requirement, RequirementReview
from prdrift.domain.requirement_review import review_requirements


class ChecklistError(Exception):
    """The checklist cannot be built: an unknown document or version; the message is one line."""


def list_approved_requirements(review: RequirementReview) -> list[Requirement] | None:
    """Return the requirements in force of the version, or None when no decision on it counts."""
    if not review.checked and not review.not_a_requirement:
        return None
    return review.checked


def build_run_checklist(
    document: DocumentKey,
    version_number: int,
    review: RequirementReview,
    run_history: RunHistory,
    tenant_id: str,
    this_run_statuses: Sequence[JudgedStatus],
) -> Checklist | None:
    """Return the checklist a PR comment shows for one checked document, or None without a list.

    The run is stored only after its comment is published, and only if it is published at all, so
    its own statuses come in this_run_statuses: the comment already shows this run, and a run that
    publishes nothing never reaches the history (ADR-0016).
    """
    approved_requirements = list_approved_requirements(review)
    if approved_requirements is None:
        return None
    stored_statuses = run_history.load_latest_statuses(
        tenant_id, document, up_to_version=version_number
    )
    return build_checklist(
        document.name,
        version_number,
        approved_requirements,
        [*stored_statuses, *this_run_statuses],
    )


def load_review_state(
    document: DocumentKey,
    version_number: int | None,
    snapshot_store: SnapshotStore,
    tenant_id: str,
) -> DocumentReviewState:
    """Return the set and decisions of the version asked for, or of the newest one.

    Raises ChecklistError for a document that is not registered and for a version it does not
    have.
    """
    newest_state = snapshot_store.load_document_review(tenant_id, document)
    if newest_state is None:
        raise ChecklistError(f"no document is registered under the name {document.name!r}")
    newest_version_number = newest_state.newest.version_number
    if version_number is None or version_number == newest_version_number:
        return newest_state
    version_state = snapshot_store.load_document_version(tenant_id, document, version_number)
    if version_state is None:
        raise ChecklistError(
            f"{document.name} has no version {version_number}; "
            f"the newest is version {newest_version_number}"
        )
    return version_state


def load_checklist(
    document: DocumentKey,
    snapshot_store: SnapshotStore,
    run_history: RunHistory,
    tenant_id: str,
    version_number: int | None = None,
) -> Checklist:
    """Return the checklist of one version of the document; None means the newest version.

    The newest version without an approved list gives a checklist without items, which renders as
    one line. A version asked for by number without an approved list raises ChecklistError: the
    person named a version that has nothing to show.
    """
    review_state = load_review_state(document, version_number, snapshot_store, tenant_id)
    version = review_state.newest
    shown_version_number = version.version_number
    review = review_requirements(
        version.requirements, review_state.decisions, version.snapshot.markdown
    )
    approved_requirements = list_approved_requirements(review)
    if approved_requirements is None:
        if version_number is not None:
            # No hint to run "prdrift approve": it decides on the newest version only.
            raise ChecklistError(
                f"version {shown_version_number} of {document.name} has no approved requirements"
            )
        return build_checklist(document.name, None, None, [])
    judged_statuses = run_history.load_latest_statuses(
        tenant_id, document, up_to_version=shown_version_number
    )
    return build_checklist(
        document.name, shown_version_number, approved_requirements, judged_statuses
    )
