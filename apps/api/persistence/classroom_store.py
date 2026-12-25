"""班级、作业指派和教师掌握度视图的持久化查询。"""

from __future__ import annotations

import time
from typing import Any, Sequence

from sqlalchemy import select

from domain.learning.mastery import knowledge_point_id, normalize_knowledge_point_name
from persistence.base import DatabaseStore
from persistence.database import decode_json, row_to_camel
from persistence.schema import (
    assignments,
    class_memberships,
    exercise_attempts,
    learning_classes,
    learning_sessions,
    lesson_documents,
    lesson_publications,
    mastery_states,
    teacher_review_events,
)


def _assignment_select(*extra_columns: Any) -> Any:
    return select(
        assignments,
        lesson_publications.c.title.label("publication_title"),
        lesson_publications.c.lesson_ids_json,
        *extra_columns,
    ).select_from(assignments.join(
        lesson_publications,
        assignments.c.publication_id == lesson_publications.c.publication_id,
    ))


class ClassroomStore(DatabaseStore):
    """保存教学编排数据，并从已有学习证据派生班级看板。"""

    def create_class(
        self, *, class_id: str, name: str, subject: str, grade_band: str, created_at: float,
    ) -> dict[str, Any]:
        with self.engine.begin() as connection:
            connection.execute(learning_classes.insert().values(
                class_id=class_id,
                name=name,
                subject=subject,
                grade_band=grade_band,
                created_at=created_at,
                updated_at=created_at,
            ))
        return self.get_class(class_id)  # type: ignore[return-value]

    def list_roster(self) -> list[dict[str, Any]]:
        """列出全部班级花名册条目，供学生端"我是谁"选择器使用。"""
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(
                    class_memberships.c.learner_id,
                    class_memberships.c.display_name,
                    class_memberships.c.class_id,
                    learning_classes.c.name.label("class_name"),
                )
                .select_from(class_memberships.join(
                    learning_classes,
                    class_memberships.c.class_id == learning_classes.c.class_id,
                ))
                .order_by(
                    learning_classes.c.name.asc(),
                    class_memberships.c.display_name.asc(),
                    class_memberships.c.learner_id.asc(),
                )
            ).mappings().all()
        return [row_to_camel(row) for row in rows]

    def get_class(self, class_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                select(learning_classes).where(learning_classes.c.class_id == class_id)
            ).mappings().first()
            if not row:
                return None
            members = connection.execute(
                select(class_memberships)
                .where(class_memberships.c.class_id == class_id)
                .order_by(class_memberships.c.display_name.asc(), class_memberships.c.learner_id.asc())
            ).mappings().all()
            assignment_rows = connection.execute(
                select(
                    assignments,
                    lesson_publications.c.title.label("publication_title"),
                    lesson_publications.c.lesson_ids_json,
                )
                .select_from(assignments.join(
                    lesson_publications,
                    assignments.c.publication_id == lesson_publications.c.publication_id,
                ))
                .where(assignments.c.class_id == class_id)
                .order_by(assignments.c.created_at.desc())
            ).mappings().all()
        return {
            **row_to_camel(row),
            "memberCount": len(members),
            "members": [row_to_camel(member, omit=("class_id",)) for member in members],
            "assignments": [self._assignment_from_row(item) for item in assignment_rows],
        }

    def list_classes(self) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(learning_classes).order_by(learning_classes.c.updated_at.desc())
            ).mappings().all()
            counts = connection.execute(select(class_memberships.c.class_id)).scalars().all()
        member_counts: dict[str, int] = {}
        for cid in counts:
            member_counts[cid] = member_counts.get(cid, 0) + 1
        return [{**row_to_camel(row), "memberCount": member_counts.get(row["class_id"], 0)} for row in rows]

    def add_member(self, *, class_id: str, learner_id: str, display_name: str, joined_at: float) -> dict[str, Any]:
        values = {
            "class_id": class_id,
            "learner_id": learner_id,
            "display_name": display_name,
            "joined_at": joined_at,
        }
        with self.engine.begin() as connection:
            if not connection.execute(
                select(learning_classes.c.class_id).where(learning_classes.c.class_id == class_id)
            ).first():
                raise LookupError("班级不存在")
            self._upsert(connection, class_memberships, values, ["class_id", "learner_id"], ["display_name"])
        return row_to_camel(values)

    def create_assignment(
        self, *, assignment_id: str, class_id: str, publication_id: str,
        title: str | None, due_at: float | None, created_at: float,
    ) -> dict[str, Any]:
        with self.engine.begin() as connection:
            if not connection.execute(
                select(learning_classes.c.class_id).where(learning_classes.c.class_id == class_id)
            ).first():
                raise LookupError("班级不存在")
            publication = connection.execute(
                select(lesson_publications).where(lesson_publications.c.publication_id == publication_id)
            ).mappings().first()
            if not publication or publication["status"] != "published":
                raise LookupError("只能指派已发布互动试卷")
            connection.execute(assignments.insert().values(
                assignment_id=assignment_id,
                class_id=class_id,
                publication_id=publication_id,
                title=title or publication["title"],
                due_at=due_at,
                status="active",
                created_at=created_at,
                updated_at=created_at,
            ))
        return self.get_assignment(assignment_id)  # type: ignore[return-value]

    def get_assignment(self, assignment_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                _assignment_select().where(assignments.c.assignment_id == assignment_id)
            ).mappings().first()
        return self._assignment_from_row(row) if row else None

    def get_assignment_by_plan(self, plan_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                _assignment_select().where(assignments.c.assignment_plan_id == plan_id)
            ).mappings().first()
        return self._assignment_from_row(row) if row else None

    def list_assignments_for_learner(self, learner_id: str, *, now: float | None = None) -> list[dict[str, Any]]:
        current_time = now if now is not None else time.time()
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(
                    assignments,
                    lesson_publications.c.title.label("publication_title"),
                    lesson_publications.c.lesson_ids_json,
                    learning_classes.c.name.label("class_name"),
                )
                .select_from(assignments.join(
                    class_memberships,
                    assignments.c.class_id == class_memberships.c.class_id,
                ).join(
                    lesson_publications,
                    assignments.c.publication_id == lesson_publications.c.publication_id,
                ).join(
                    learning_classes,
                    assignments.c.class_id == learning_classes.c.class_id,
                ))
                .where(class_memberships.c.learner_id == learner_id, assignments.c.status == "active")
                .order_by(assignments.c.due_at.asc().nullslast(), assignments.c.created_at.desc())
            ).mappings().all()
            sessions = connection.execute(
                select(learning_sessions).where(
                    learning_sessions.c.learner_id == learner_id,
                    learning_sessions.c.assignment_id.in_([row["assignment_id"] for row in rows] or ["__none__"]),
                )
            ).mappings().all()
            attempts = connection.execute(
                select(exercise_attempts.c.session_id, exercise_attempts.c.question_id, exercise_attempts.c.created_at)
                .where(exercise_attempts.c.session_id.in_([row["session_id"] for row in sessions] or ["__none__"]))
            ).mappings().all()
        attempts_by_session: dict[str, set[str]] = {}
        for attempt in attempts:
            attempts_by_session.setdefault(attempt["session_id"], set()).add(attempt["question_id"])
        sessions_by_assignment: dict[str, list[Any]] = {}
        for session in sessions:
            sessions_by_assignment.setdefault(session["assignment_id"], []).append(session)
        result = []
        for row in rows:
            assignment = self._assignment_from_row(row)
            assignment_sessions = sessions_by_assignment.get(row["assignment_id"], [])
            attempted_count = len({
                qid
                for session in assignment_sessions
                for qid in attempts_by_session.get(session["session_id"], set())
            })
            session = max(assignment_sessions, key=lambda item: item["updated_at"]) if assignment_sessions else None
            assignment.update({
                "learnerId": learner_id,
                "sessionId": session["session_id"] if session else None,
                "attemptedCount": attempted_count,
                "progress": round(attempted_count / assignment["questionCount"], 4) if assignment["questionCount"] else 0,
                "learnerStatus": self._progress_status(
                    attempted_count, assignment["questionCount"], assignment["dueAt"], current_time,
                ),
            })
            result.append(assignment)
        return result

    def add_assignment_session(self, *, assignment_id: str, learner_id: str) -> dict[str, Any]:
        """Validate that a learner belongs to the assignment before starting a session."""
        with self.engine.connect() as connection:
            row = connection.execute(
                select(assignments.c.assignment_id, assignments.c.publication_id)
                .select_from(assignments.join(
                    class_memberships,
                    assignments.c.class_id == class_memberships.c.class_id,
                ))
                .where(
                    assignments.c.assignment_id == assignment_id,
                    assignments.c.status == "active",
                    class_memberships.c.learner_id == learner_id,
                )
            ).mappings().first()
        if not row:
            raise LookupError("作业不存在或学生不属于该班级")
        return dict(row)

    def record_teacher_review(
        self,
        *,
        event_id: str,
        class_id: str,
        assignment_id: str,
        learner_id: str,
        question_id: str | None,
        knowledge_point_id: str | None,
        action: str,
        mastery_score: float | None,
        corrected_assessment: str | None,
        note: str | None,
        created_at: float,
    ) -> dict[str, Any]:
        """Append a teacher decision after validating its assignment scope."""
        values = {
            "event_id": event_id,
            "class_id": class_id,
            "assignment_id": assignment_id,
            "learner_id": learner_id,
            "question_id": question_id,
            "knowledge_point_id": knowledge_point_id,
            "action": action,
            "mastery_score": mastery_score,
            "corrected_assessment": corrected_assessment,
            "note": note,
            "created_at": created_at,
        }
        with self.engine.begin() as connection:
            assignment = connection.execute(
                select(assignments, lesson_publications.c.lesson_ids_json)
                .select_from(assignments.join(
                    lesson_publications,
                    assignments.c.publication_id == lesson_publications.c.publication_id,
                ))
                .where(assignments.c.assignment_id == assignment_id, assignments.c.class_id == class_id)
            ).mappings().first()
            if not assignment:
                raise LookupError("作业不存在或不属于该班级")
            if not connection.execute(
                select(class_memberships.c.learner_id).where(
                    class_memberships.c.class_id == class_id,
                    class_memberships.c.learner_id == learner_id,
                )
            ).first():
                raise LookupError("学生不属于该班级")
            lesson_ids = decode_json(assignment["lesson_ids_json"]) or []
            lessons = connection.execute(
                select(lesson_documents.c.question_json, lesson_documents.c.knowledge_points_json, lesson_documents.c.title)
                .where(lesson_documents.c.lesson_id.in_(lesson_ids or ["__none__"]))
            ).mappings().all()
            point_ids = {p["knowledgePointId"] for p in self._publication_points(self._assignment_from_row(assignment), lessons)}
            question_ids = {(decode_json(lesson["question_json"]) or {}).get("question", {}).get("id") for lesson in lessons}
            if action == "mastery_override" and (not knowledge_point_id or mastery_score is None):
                raise ValueError("掌握度覆盖必须指定知识点和分数")
            if action in {"reviewed", "overturned"} and not question_id:
                raise ValueError("题目复核必须指定题目")
            if question_id and question_id not in question_ids:
                raise LookupError("题目不属于该作业")
            if knowledge_point_id and knowledge_point_id not in point_ids:
                raise LookupError("知识点不属于该作业")
            if action == "overturned" and not corrected_assessment:
                raise ValueError("推翻判题必须提供修正后的判定")
            connection.execute(teacher_review_events.insert().values(**values))
        return row_to_camel(values)

    def class_dashboard(self, class_id: str, *, assignment_id: str | None = None, now: float | None = None) -> dict[str, Any]:
        current_time = now if now is not None else time.time()
        with self.engine.connect() as connection:
            class_row = connection.execute(
                select(learning_classes).where(learning_classes.c.class_id == class_id)
            ).mappings().first()
            if not class_row:
                raise LookupError("班级不存在")
            members = connection.execute(
                select(class_memberships).where(class_memberships.c.class_id == class_id)
                .order_by(class_memberships.c.display_name.asc(), class_memberships.c.learner_id.asc())
            ).mappings().all()
            assignment_query = _assignment_select().where(assignments.c.class_id == class_id)
            assignment_query = (
                assignment_query.where(assignments.c.assignment_id == assignment_id)
                if assignment_id
                else assignment_query.order_by(assignments.c.created_at.desc()).limit(1)
            )
            assignment_row = connection.execute(assignment_query).mappings().first()
            if not assignment_row:
                raise LookupError("班级还没有作业")
            assignment = self._assignment_from_row(assignment_row)
            learner_ids = [member["learner_id"] for member in members]
            sessions = connection.execute(
                select(learning_sessions).where(
                    learning_sessions.c.assignment_id == assignment["assignmentId"],
                    learning_sessions.c.learner_id.in_(learner_ids or ["__none__"]),
                )
            ).mappings().all()
            session_ids = [session["session_id"] for session in sessions]
            attempt_rows = connection.execute(
                select(
                    exercise_attempts.c.session_id,
                    exercise_attempts.c.question_id,
                    exercise_attempts.c.knowledge_point_id,
                    exercise_attempts.c.assessment,
                )
                .where(exercise_attempts.c.session_id.in_(session_ids or ["__none__"]))
            ).mappings().all()
            lesson_rows = connection.execute(
                select(lesson_documents.c.question_json, lesson_documents.c.knowledge_points_json, lesson_documents.c.title)
                .where(lesson_documents.c.lesson_id.in_(assignment["lessonIds"] or ["__none__"]))
            ).mappings().all()
            states = connection.execute(
                select(mastery_states).where(mastery_states.c.learner_id.in_(learner_ids or ["__none__"]))
            ).mappings().all()
            review_rows = connection.execute(
                select(teacher_review_events)
                .where(
                    teacher_review_events.c.assignment_id == assignment["assignmentId"],
                    teacher_review_events.c.learner_id.in_(learner_ids or ["__none__"]),
                )
                .order_by(teacher_review_events.c.created_at.asc(), teacher_review_events.c.event_id.asc())
            ).mappings().all()
        points = self._publication_points(assignment, lesson_rows)
        point_ids = {point["knowledgePointId"] for point in points}
        state_by_learner = {
            (state["learner_id"], state["knowledge_point_id"]): state
            for state in states
            if state["knowledge_point_id"] in point_ids
        }
        session_learner = {session["session_id"]: session["learner_id"] for session in sessions}
        attempted_by_learner: dict[str, set[str]] = {}
        attempts_by_point: dict[str, list[dict[str, Any]]] = {}
        session_by_learner: dict[str, Any] = {}
        for session in sessions:
            previous = session_by_learner.get(session["learner_id"])
            if previous is None or session["updated_at"] > previous["updated_at"]:
                session_by_learner[session["learner_id"]] = session
        for row in attempt_rows:
            learner_id = session_learner.get(row["session_id"])
            if learner_id:
                attempted_by_learner.setdefault(learner_id, set()).add(row["question_id"])
                if row["knowledge_point_id"] in point_ids:
                    attempts_by_point.setdefault(row["knowledge_point_id"], []).append({
                        "learnerId": learner_id,
                        "questionId": row["question_id"],
                        "assessment": row["assessment"],
                    })
        latest_overrides: dict[tuple[str, str], Any] = {}
        latest_question_reviews: dict[tuple[str, str], Any] = {}
        for review in review_rows:
            if review["action"] == "mastery_override" and review["knowledge_point_id"]:
                latest_overrides[(review["learner_id"], review["knowledge_point_id"])] = review
            if review["question_id"] and review["action"] in {"reviewed", "overturned"}:
                latest_question_reviews[(review["learner_id"], review["question_id"])] = review

        effective_scores: dict[tuple[str, str], tuple[float, str]] = {
            key: (float(state["score"]), "ai")
            for key, state in state_by_learner.items()
            if state.get("evidence_count", 0)
        }
        for key, review in latest_overrides.items():
            effective_scores[key] = (float(review["mastery_score"]), "teacher")
        member_names = {m["learner_id"]: m["display_name"] for m in members}
        students = []
        for member in members:
            lid = member["learner_id"]
            attempted_count = len(attempted_by_learner.get(lid, set()))
            scores = [score for (sid, _), (score, _) in effective_scores.items() if sid == lid]
            students.append({
                "learnerId": lid,
                "displayName": member["display_name"],
                "sessionId": session_by_learner.get(lid, {}).get("session_id"),
                "attemptedCount": attempted_count,
                "questionCount": assignment["questionCount"],
                "progress": round(attempted_count / assignment["questionCount"], 4) if assignment["questionCount"] else 0,
                "status": self._progress_status(attempted_count, assignment["questionCount"], assignment["dueAt"], current_time),
                "averageMastery": round(sum(scores) / len(scores), 4) if scores else None,
            })

        knowledge_point_views = []
        for point in points:
            pid = point["knowledgePointId"]
            point_scores = [
                (m["learner_id"], effective_scores[(m["learner_id"], pid)])
                for m in members
                if (m["learner_id"], pid) in effective_scores
            ]
            distribution = {"notStarted": len(members) - len(point_scores), "needsSupport": 0, "developing": 0, "mastered": 0}
            for _, (score, _) in point_scores:
                bucket = "mastered" if score >= 0.7 else "developing" if score >= 0.4 else "needsSupport"
                distribution[bucket] += 1
            evidence = [
                {
                    **attempt,
                    "displayName": member_names[attempt["learnerId"]],
                    "reviewStatus": rev["action"] if rev else "unreviewed",
                    "correctedAssessment": rev["corrected_assessment"] if rev else None,
                }
                for attempt in attempts_by_point.get(pid, [])
                for rev in (latest_question_reviews.get((attempt["learnerId"], attempt["questionId"])),)
            ]
            knowledge_point_views.append({
                **point,
                "observedStudentCount": len(point_scores),
                "overriddenStudentCount": sum(source == "teacher" for _, (_, source) in point_scores),
                "averageScore": round(sum(score for _, (score, _) in point_scores) / len(point_scores), 4) if point_scores else None,
                "distribution": distribution,
                "evidence": evidence,
            })
        completed_count = sum(student["status"] == "completed" for student in students)
        started_count = sum(student["status"] != "not_started" for student in students)
        judged = {
            (session_learner[row["session_id"]], row["question_id"])
            for row in attempt_rows
            if row["session_id"] in session_learner
        }
        reviewed = {
            (r["learner_id"], r["question_id"])
            for r in review_rows
            if r["question_id"] and r["action"] in {"reviewed", "overturned"}
        }
        overturned = {key for key, r in latest_question_reviews.items() if r["action"] == "overturned"}
        reviewed_judged = reviewed & judged
        overturned_judged = overturned & judged
        return {
            "class": row_to_camel(class_row, omit=("created_at", "updated_at")),
            "assignment": assignment,
            "summary": {
                "memberCount": len(members),
                "startedCount": started_count,
                "completedCount": completed_count,
                "completionRate": round(completed_count / len(members), 4) if members else None,
            },
            "students": students,
            "knowledgePoints": knowledge_point_views,
            "reviewMetrics": {
                "judgedCount": len(judged),
                "reviewedCount": len(reviewed_judged),
                "overturnedCount": len(overturned_judged),
                "reviewRate": round(len(reviewed_judged) / len(judged), 4) if judged else None,
                "overturnRate": round(len(overturned_judged) / len(reviewed_judged), 4) if reviewed_judged else None,
                "overrideCount": len(latest_overrides),
            },
            "metricDefinition": "掌握度只统计已有作答证据的学生；未开始不等于掌握度为 0。",
        }

    @staticmethod
    def _assignment_from_row(row: Any) -> dict[str, Any]:
        lesson_ids = decode_json(row.get("lesson_ids_json")) or []
        return {
            **row_to_camel(row, omit=("lesson_ids_json",)),
            "assignmentPlanId": row.get("assignment_plan_id"),
            "publicationTitle": row.get("publication_title") or row["title"],
            "className": row.get("class_name"),
            "dueAt": row.get("due_at"),
            "lessonIds": lesson_ids,
            "questionCount": len(lesson_ids),
        }

    @staticmethod
    def _progress_status(attempted_count: int, question_count: int, due_at: float | None, now: float) -> str:
        if question_count > 0 and attempted_count >= question_count:
            return "completed"
        if due_at is not None and due_at < now:
            return "overdue"
        return "in_progress" if attempted_count > 0 else "not_started"

    @staticmethod
    def _publication_points(assignment: dict[str, Any], lesson_rows: Sequence[Any]) -> list[dict[str, Any]]:
        points_by_id: dict[str, dict[str, Any]] = {}
        for lesson in lesson_rows:
            question = (decode_json(lesson["question_json"]) or {}).get("question") or {}
            name = normalize_knowledge_point_name(
                question.get("knowledgePoint")
                or (decode_json(lesson["knowledge_points_json"]) or [None])[0]
                or lesson["title"]
            )
            point_id = knowledge_point_id(assignment["publicationId"], name)
            points_by_id[point_id] = {"knowledgePointId": point_id, "knowledgePoint": name}
        return sorted(points_by_id.values(), key=lambda item: item["knowledgePoint"])
