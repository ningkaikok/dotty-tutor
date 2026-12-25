"""Teacher-reviewed, source-grounded courseware orchestration facade.

Lifecycle responsibilities are split across dedicated modules:
- ``courseware_base.py``: source locking, reference validation, and runtime audit
- ``courseware_plan_validation.py``: whole-book non-instructional page verification
- ``courseware_planning.py``: coverage, planning, plan editing, and approval
- ``courseware_generation.py``: controlled assets and per-page authoring jobs
- ``courseware_publishing.py``: editing, review, immutable publication, and playback
"""

from __future__ import annotations

from application.services.courseware_base import WHOLE_BOOK_AUDIT_KEYS
from application.services.courseware_planning import CoursewarePlanningMixin
from application.services.courseware_publishing import CoursewarePublishingMixin

_WHOLE_BOOK_AUDIT_KEYS = WHOLE_BOOK_AUDIT_KEYS


class CoursewareService(CoursewarePlanningMixin, CoursewarePublishingMixin):
    """Coordinate planning, per-page authoring, review, publication, and playback."""


__all__ = ["CoursewareService"]
