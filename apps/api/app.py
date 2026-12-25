"""Dotty Tutor 的 ASGI 组合根。

使用 ``uvicorn app:app`` 启动本模块。业务逻辑分别属于 route、service、runtime 和 store；
此文件只创建对象、注入依赖并注册路由。
"""

import os
from pathlib import Path

from application import create_app
from application.ai_review_jobs import build_ai_review_registry
from application.chapter_jobs import build_chapter_registry
from application.courseware_jobs import build_courseware_registry
from application.job_registry import merge_registries
from application.lesson_media_jobs import build_lesson_media_registry
from application.mistake_jobs import build_mistake_registry
from application.quality_review_runs_jobs import build_quality_review_runs_registry
from application.services.assignment_planning import AssignmentPlanningService
from application.services.chapter_courses import ChapterCourseService
from application.services.courseware import CoursewareService
from application.services.courseware_ai_review import CoursewareAiReviewService
from application.services.courseware_automation import CoursewareAutomationService
from application.services.courseware_search import CoursewareSearchService
from application.services.courseware_unit import CoursewareUnitService
from application.services.lesson_generation import (
    generate_lesson,
    generate_variation_lesson,
    question_payload,
)
from application.services.lesson_media import LessonMediaService
from application.services.material_courses import MaterialCourseService
from application.services.personalized_assignment import PersonalizedAssignmentService
from application.services.quality_review import QualityReviewService
from application.services.quality_review_runs import QualityReviewRunsService
from application.services.stateful_tutor import StatefulTutor
from application.services.tutor_input_service import TutorInputService
from application.services.tutor_model_evaluation import TutorModelEvaluationService
from application.services.tutor_search_service import TutorSearchService
from application.services.voice_tutor import VoiceTutorService
from application.services.whole_book import WholeBookService
from application.whole_book_jobs import (
    add_whole_book_completion_hooks,
    build_whole_book_registry,
)
from domain.questions.pipeline import build_question_content_blocks
from domain.questions.student_view import student_mistake_item
from infrastructure.runtime.model_runtime import ModelRuntime
from infrastructure.runtime.model_runtime import runtime as generation_runtime
from infrastructure.runtime.tts_runtime import TtsRuntime
from infrastructure.runtime.tutor_observation_adapter import TutorObservationAdapter
from infrastructure.runtime.voice_transcription import VoiceTranscriptionRuntime
from mistake_recognition import build_mistake_recognizer
from persistence.ai_review_store import AiReviewStore
from persistence.app_store import get_application_store
from persistence.assignment_planning_store import AssignmentPlanningStore
from persistence.auth_store import AuthSessionStore
from persistence.courseware_store import CoursewareStore
from persistence.courseware_unit_store import CoursewareUnitStore
from persistence.lesson_media_store import LessonMediaStore
from persistence.metrics_store import MetricsStore
from persistence.mistake_store import MistakeStore
from persistence.prompt_store import PromptStore
from persistence.quality_review_runs_store import QualityReviewRunsStore
from persistence.quality_review_store import QualityReviewStore
from persistence.review_store import ReviewStore
from persistence.search_store import TutorSearchStore
from persistence.tutoring_store import TutoringStore
from persistence.variation_store import VariationStore
from persistence.voice_store import VoiceStore
from prompts import configure_prompt_source
from publication_revision import PublicationRevisionService
from routers.auth_routes import build_auth_router
from routers.chapter_routes import build_chapter_router
from routers.classroom_routes import build_classroom_router
from routers.continuous_learning_routes import build_continuous_learning_router
from routers.courseware_routes import build_courseware_router
from routers.courseware_search_routes import build_courseware_search_router
from routers.courseware_unit_routes import build_courseware_unit_router
from routers.dependency_preflight_routes import build_dependency_preflight_router
from routers.learning_routes import build_learning_router
from routers.lesson_media_routes import build_lesson_media_router
from routers.mistake_routes import build_mistake_router
from routers.practice_routes import build_practice_router
from routers.prompt_routes import build_prompt_router
from routers.publication_routes import build_publication_router
from routers.quality_review_routes import build_quality_review_router
from routers.quality_review_runs_routes import build_quality_review_runs_router
from routers.review_routes import build_review_router
from routers.runtime_routes import build_runtime_router
from routers.textbook_routes import job_store as background_job_store
from routers.textbook_routes import processing_service, textbook_job_registry
from routers.textbook_routes import router as textbook_router
from routers.tutor_input_routes import build_tutor_input_router
from routers.tutor_search_routes import build_tutor_search_router
from routers.tutoring_routes import build_tutoring_router
from routers.voice_routes import build_voice_router
from routers.whole_book_routes import build_whole_book_router
from run_audit import RunAudit
from textbook_ocr import resolve_ocr_text
from variation_service import VariationService

app = create_app()
store = get_application_store()
auth_session_store = AuthSessionStore(engine=store.engine)
app.state.auth_session_store = auth_session_store
app.state.background_job_store = background_job_store
app.include_router(build_auth_router(session_store=auth_session_store))
app.include_router(build_dependency_preflight_router())
quality_review_store = QualityReviewStore(engine=store.engine, data_root=str(store.root))
lesson_media_store = LessonMediaStore(engine=store.engine, data_root=str(store.root))
courseware_store = CoursewareStore(engine=store.engine)
quality_review_service = QualityReviewService(
    quality_review_store,
    auth_mode=os.getenv("AUTH_MODE", "demo").strip().lower(),
    source_root=Path(os.getenv("DOTTY_QUALITY_REVIEW_SOURCE_DIR", str(store.root / "quality-review" / "sources"))),
    source_store=store,
    chapter_store=store,
    media_store=lesson_media_store,
    courseware_store=courseware_store,
)
app.include_router(build_quality_review_router(quality_review_service))
prompt_store = PromptStore(engine=store.engine)
app.include_router(build_prompt_router(store=prompt_store))
if os.getenv("DOTTY_CONTENT_EDITOR_TOKEN") or os.getenv("DOTTY_CONTENT_PUBLISHER_TOKEN"):
    configure_prompt_source(prompt_store.active_templates)

# 运行时配置、教材和正式学习记录共享同一数据库引擎，避免一次请求跨多个事务真相源。
# 模型调用边界指标的共享存储；生成/陪练两个 Runtime 实例都写入同一张表。
metrics_store = MetricsStore(engine=store.engine)
generation_runtime.metrics_store = metrics_store
tutor_runtime = ModelRuntime(env_prefix="TUTOR_", metrics_store=metrics_store)
quality_review_runs_store = QualityReviewRunsStore(engine=store.engine)
quality_review_runs_service = QualityReviewRunsService(
    store=quality_review_runs_store,
    review_store=quality_review_store,
    runtime=tutor_runtime,
    jobs=background_job_store,
)
app.include_router(build_quality_review_runs_router(quality_review_runs_service))
tutor_model_evaluation = TutorModelEvaluationService(
    runtime=tutor_runtime,
    candidates_path=Path(__file__).resolve().parent
    / "evaluation"
    / "benchmark"
    / "review_queue"
    / "reviewed_synthetic.jsonl",
)
app.include_router(build_runtime_router(
    store=store,
    question_payload=question_payload,
    tutor_runtime=tutor_runtime,
    metrics_store=metrics_store,
    tutor_model_evaluation=tutor_model_evaluation,
))
# 错题域复用同一引擎；学习路由通过显式依赖把试卷错答写入错题本，不让 app.py 承担业务判断。
mistake_store = MistakeStore(engine=store.engine, data_root=store.root, file_assets=store.file_assets)
assignment_planning_service = AssignmentPlanningService(
    store=store,
    planning_store=AssignmentPlanningStore(engine=store.engine),
    mistake_store=mistake_store,
    # The local demo stays deterministic; deployments can opt into the shared
    # generation runtime and the same response validator still enforces its boundary.
    runtime=generation_runtime if os.getenv("ASSIGNMENT_PLANNER_ENABLED") == "1" else None,
)
app.include_router(build_learning_router(store=store, mistake_store=mistake_store))
personalized_assignment_service = PersonalizedAssignmentService(
    store=store,
    planning_service=assignment_planning_service,
    model_runtime=generation_runtime,
)
app.include_router(build_classroom_router(
    store=store,
    planning_service=assignment_planning_service,
    personalized_service=personalized_assignment_service,
))
publication_revision_service = PublicationRevisionService(
    store=store,
    processing_service=processing_service,
)
app.include_router(build_publication_router(
    store=store,
    revision_service=publication_revision_service,
))
chapter_course_service = ChapterCourseService(store, jobs=background_job_store, generation_runtime=generation_runtime)
courseware_service = CoursewareService(
    store=courseware_store,
    chapters=chapter_course_service,
    jobs=background_job_store,
    runtime=generation_runtime,
    prompt_store=prompt_store,
)
source_preparation_service = MaterialCourseService(chapter_course_service, processing_service.ocr_runtime, courseware=courseware_service)
app.state.courseware_service = courseware_service
app.state.courseware_store = courseware_store
courseware_unit_service = CoursewareUnitService(
    courseware=courseware_service, store=CoursewareUnitStore(engine=store.engine),
)
app.include_router(build_courseware_unit_router(courseware_unit_service))
app.include_router(build_chapter_router(
    chapter_course_service,
    source_preparation_service=source_preparation_service,
))
app.include_router(textbook_router)

# Media and voice reuse the published source service while keeping their durable
# revisions and learner conversations in separate PostgreSQL domains.
lesson_media_service = LessonMediaService(
    chapter_service=chapter_course_service,
    courseware_service=courseware_service,
    media_store=lesson_media_store,
    jobs=background_job_store,
    speech_runtime=TtsRuntime(),
)
app.include_router(build_lesson_media_router(lesson_media_service))
voice_store = VoiceStore(engine=store.engine, data_root=str(store.root))
voice_service = VoiceTutorService(
    store=voice_store,
    chapter_service=chapter_course_service,
    tutor_runtime=tutor_runtime,
    stt_runtime=VoiceTranscriptionRuntime(),
    courseware_service=courseware_service,
)
app.include_router(build_voice_router(service=voice_service))
# Review evidence uses a separate model; automated completion stays in its own orchestration.
ai_review_service = CoursewareAiReviewService(
    courseware=courseware_service,
    store=AiReviewStore(engine=store.engine),
    jobs=background_job_store,
    runtime=generation_runtime,
    quality_review=quality_review_service,
)
courseware_service.automation = CoursewareAutomationService(courseware=courseware_service, reviewer=ai_review_service)
whole_book_service = WholeBookService(
    store=store,
    jobs=background_job_store,
    material_courses=source_preparation_service,
    courseware=courseware_service,
)
app.state.whole_book_service = whole_book_service
app.include_router(build_whole_book_router(whole_book_service))
app.include_router(build_courseware_router(
    courseware_service, media_service=lesson_media_service, voice_service=voice_service,
    ai_review_service=ai_review_service,
))

# 多轮消息单独存储，且在归档错题时清理对应线程；题目记录本身仍保留，便于恢复。
tutoring_store = TutoringStore(engine=store.engine)
stateful_tutor = StatefulTutor(runtime=tutor_runtime)
tutor_input_service = TutorInputService(
    store=tutoring_store,
    observation_adapter=TutorObservationAdapter(runtime=tutor_runtime),
)
tutor_search_store = TutorSearchStore(engine=store.engine)
tutor_search_service = TutorSearchService(search_store=tutor_search_store)
app.include_router(build_courseware_search_router(CoursewareSearchService(
    service=courseware_service, search_store=tutor_search_store,
)))

# 错题域复用 OCR/生成函数，但使用独立表与路由，防止教材页面状态渗入个人错题。
mistake_recognizer = build_mistake_recognizer(
    resolve_ocr_text=resolve_ocr_text,
    generate_lesson=generate_lesson,
    build_content_blocks=build_question_content_blocks,
    model_runtime=generation_runtime,
)
app.include_router(build_mistake_router(
    store=mistake_store,
    recognize=mistake_recognizer,
    archive_cleanup=tutoring_store.delete_for_mistake,
    job_store=background_job_store,
))

# The API and Worker share one registry composition. Keeping the domain handlers
# separate preserves the existing textbook registry while allowing the worker
# process to execute queued mistake imports too.
mistake_job_registry = build_mistake_registry(
    store=mistake_store,
    recognize=mistake_recognizer,
    project_result=student_mistake_item,
)
job_registry = merge_registries(
    textbook_job_registry,
    mistake_job_registry,
    build_chapter_registry(chapter_course_service, source_preparation_service),
    build_courseware_registry(courseware_service),
    build_ai_review_registry(ai_review_service),
    build_lesson_media_registry(lesson_media_service),
    build_quality_review_runs_registry(quality_review_runs_service),
    build_whole_book_registry(whole_book_service),
)
job_registry = add_whole_book_completion_hooks(job_registry, whole_book_service)

app.include_router(build_tutoring_router(
    mistake_store=mistake_store,
    tutoring_store=tutoring_store,
    tutor=stateful_tutor,
    run_audit=RunAudit(store),
))
app.include_router(build_tutor_input_router(
    tutoring_store=tutoring_store,
    input_service=tutor_input_service,
    mistake_store=mistake_store,
))
app.include_router(build_tutor_search_router(
    store=store,
    search_service=tutor_search_service,
    search_store=tutor_search_store,
))

# 计分变式练习与自由对话分开持久化。这样作答证据保持不可变，掌握度和复习策略也不会依赖
# 难以稳定重放的聊天文本。
variation_store = VariationStore(engine=store.engine)
variation_service = VariationService(generator=generate_variation_lesson)
review_store = ReviewStore(engine=store.engine)
app.include_router(build_practice_router(
    mistake_store=mistake_store,
    tutoring_store=tutoring_store,
    variation_store=variation_store,
    variation_service=variation_service,
    review_store=review_store,
))
app.include_router(build_review_router(
    mistake_store=mistake_store,
    review_store=review_store,
    variation_service=variation_service,
    engine=store.engine,
))
app.include_router(build_continuous_learning_router(
    assignment_store=store,
    learning_store=store,
    mistake_store=mistake_store,
    review_store=review_store,
    variation_service=variation_service,
))
