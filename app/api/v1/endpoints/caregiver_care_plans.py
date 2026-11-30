"""Care plans for a caregiver's clients (slice B1). Mounted under /caregiver.

Every refusal for lack of access is one 404 ``"Care plan not found"``: the same body whether the booking, the plan or the
client exists, so a response never works as an oracle. A caregiver who has access but is not a nurse gets 403
``not_a_nurse`` on authoring routes (access is checked first, so that 403 never leaks the existence of a plan). Health data:
every response is ``Cache-Control: no-store``.
"""

from datetime import date, datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import BackgroundTasks, APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.api.deps import get_current_caregiver, get_db
from app.db.models.care_plan import CarePlan, CarePlanGoal, CarePlanMedication, CarePlanTask
from app.db.models.caregiver import Caregiver
from app.db.models.user import User
from app.schemas.care_plan import (
    CandidateList, CarePlanCreate, CarePlanList, CarePlanOut, CarePlanPatch, CompletionIn, CompletionOut, GoalCreate,
    GoalPatch, GoalWriteResult, MEDICATION_NOTICE, MedicationCreate, MedicationPatch, MedicationStop, MedicationWriteResult,
    ObservationCategory, ObservationIn, ObservationList, ObservationOut, Progress, TaskCreate, TaskDay, TaskPatch,
    TaskWriteResult, TemplateDetail, TemplateList, VisitCarePlan,
)
from app.services import care_plan_medications as meds
from app.services import offline_entries as offline
from app.services import medication_ai_check
from app.services import care_plan_observations as notes
from app.services import care_plan_tasks as tasks
from app.services import care_plans as svc
from app.services.care_plan_access import (
    NotANurse, PlanAccess, PlanNotAvailable, is_care_plan_author, require_author, resolve_grace_access_for_plan,
    resolve_grace_access_for_booking, resolve_late_access_for_plan, resolve_plan_access,
    resolve_plan_access_for_plan,
)

NOT_FOUND = "Care plan not found"
NOT_A_NURSE = {"code": "not_a_nurse", "message": "Only nurses can create or change a care plan."}
# Any caregiver may start and edit a plan from a template flagged `caregiver_can_use` (Elderly). Medicines: any caregiver with a
# live visit may add and edit (a non-nurse must confirm the supervisor liaison); only a nurse may stop one.



def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


class ScrubbedValidationRoute(APIRoute):
    """FastAPI's 422 echoes the rejected value (`input`). On care plan routes that value is health text, so the error names
    the field and the rule, never the value."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def scrubbed(request):
            try:
                return await handler(request)
            except RequestValidationError as exc:
                raise RequestValidationError([{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]) from None

        return scrubbed


router = APIRouter(dependencies=[Depends(_no_store)], route_class=ScrubbedValidationRoute)

NO_ACCESS = {404: {"description": "No access of any kind (not your booking, not live, no such plan or client). "
                                  "One answer for all of these."}}
NURSE_ONLY = {403: {"description": "`not_a_nurse`: the caregiver has no nurse skill."}}


def _caregiver(db: Session, user: User) -> Caregiver:
    caregiver = db.query(Caregiver).filter(Caregiver.user_id == user.id).first()
    if caregiver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return caregiver


def _nurse(db: Session, caregiver: Caregiver, *, plan: Optional[CarePlan] = None,
           template: Optional[Any] = None) -> None:
    """403 ``not_a_nurse`` unless the caller is a nurse, or the plan or template is one any caregiver may use."""
    try:
        require_author(db, caregiver, plan=plan, template=template)
    except NotANurse:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_A_NURSE)


def _plan_access(db: Session, caregiver: Caregiver, plan_id: UUID, *,
                 note_grace: bool = False) -> tuple[CarePlan, PlanAccess]:
    """Access to a plan through a live visit. ``note_grace``: the assigned nurse may also reach it for the 2 hours after the
    visit (the note routes and the plan read only; never an edit or a tick)."""
    plan = db.get(CarePlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    try:
        return plan, resolve_plan_access_for_plan(db, caregiver, plan)
    except PlanNotAvailable:
        if note_grace:
            try:
                return plan, resolve_grace_access_for_plan(db, caregiver, plan)
            except PlanNotAvailable:
                pass
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def _booking_access(db: Session, caregiver: Caregiver, booking_id: UUID) -> PlanAccess:
    try:
        return resolve_plan_access(db, caregiver, booking_id)
    except PlanNotAvailable:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def _refuse(exc: svc.CarePlanError, **extra: Any) -> HTTPException:
    codes = {
        svc.PlanNotEditable: status.HTTP_409_CONFLICT, svc.VersionConflict: status.HTTP_409_CONFLICT,
        svc.CarePlanExists: status.HTTP_409_CONFLICT, svc.ClientNotIdentified: status.HTTP_409_CONFLICT,
        svc.TemplateNotFound: status.HTTP_404_NOT_FOUND, svc.InvalidPlan: status.HTTP_422_UNPROCESSABLE_ENTITY,
        svc.VisitNotInProgress: status.HTTP_409_CONFLICT, svc.TaskDateNotToday: status.HTTP_422_UNPROCESSABLE_ENTITY,
        svc.TaskNotScheduled: status.HTTP_422_UNPROCESSABLE_ENTITY, meds.MedicationStopped: status.HTTP_409_CONFLICT,
        meds.SupervisorLiaisonRequired: status.HTTP_422_UNPROCESSABLE_ENTITY,
    }
    return HTTPException(status_code=codes[type(exc)], detail={"code": exc.code, "message": exc.message, **extra})


def _conflict(db: Session, caregiver: Caregiver, plan_id: UUID, exc: svc.VersionConflict) -> HTTPException:
    """409 with the current plan, so the app can reload without another round trip."""
    db.expire_all()
    plan, access = _plan_access(db, caregiver, plan_id)
    return _refuse(exc, plan=CarePlanOut.model_validate(svc.build_plan(db, caregiver, access, plan)).model_dump(mode="json"))


# --- templates (nurses) ---------------------------------------------------------------------------------------------

@router.get("/care-plan-templates", response_model=TemplateList)
def list_templates(current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """The seeded templates for the Templates tab. Not yet clinically reviewed while ``clinical_review_status`` is pending.
    A nurse sees all of them; any other caregiver sees only the ones with `caregiver_can_use` (Elderly)."""
    caregiver = _caregiver(db, current_user)
    return svc.list_templates(db, caregiver_templates_only=not is_care_plan_author(db, caregiver))


@router.get("/care-plan-templates/{template_id}", response_model=TemplateDetail,
            responses={**NURSE_ONLY, 404: {"description": "No such (active) template."}})
def get_template(template_id: UUID, current_user: User = Depends(get_current_caregiver),
                 db: Session = Depends(get_db)) -> Any:
    """Preview: the goals, tasks and special instructions a plan created from this template starts with. 403 `not_a_nurse`
    for a template a non-nurse caregiver may not use."""
    caregiver = _caregiver(db, current_user)
    try:
        template = svc.get_template(db, template_id)
    except svc.TemplateNotFound as exc:
        raise _refuse(exc)
    _nurse(db, caregiver, template=template)
    return svc.template_detail(template)


# --- lists and the visit summary --------------------------------------------------------------------------------------

@router.get("/care-plans", response_model=CarePlanList)
def list_care_plans(
    plan_status: str = Query("active", alias="status", pattern="^(active|completed)$"),
    q: Optional[str] = Query(None, max_length=100, description="Search by client name."),
    current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db),
) -> Any:
    """The Assigned Care Plan tab: plans for the clients of my live visits (accepted, on the way or in progress)."""
    result = svc.list_assigned(db, _caregiver(db, current_user), plan_status, q)
    tasks.add_progress_percent(db, result["items"])
    return result


@router.get("/care-plans/candidates", response_model=CandidateList)
def list_candidates(current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """The client picker for "Use template": clients of my live visits who have no active plan yet. Declared before
    ``/care-plans/{plan_id}`` so the word is not read as an id."""
    caregiver = _caregiver(db, current_user)
    return svc.list_candidates(db, caregiver)


@router.get("/bookings/{booking_id}/care-plan", response_model=VisitCarePlan, responses=NO_ACCESS)
def get_visit_care_plan(booking_id: UUID, current_user: User = Depends(get_current_caregiver),
                        db: Session = Depends(get_db)) -> Any:
    """Care plan summary for one visit. 200 with ``plan: null`` means access is fine and the client has no active plan yet;
    ``subject_ready: false`` means this visit's client cannot be identified (an app booking for someone else); 404 means no
    access. The assigned nurse also gets it for the 2 hours after the visit was completed (`can_author` is then false: a plan is
    created during a live visit), so the app can find the plan to add a note to."""
    caregiver = _caregiver(db, current_user)
    try:
        access = resolve_plan_access(db, caregiver, booking_id)
    except PlanNotAvailable:
        try:
            access = resolve_grace_access_for_booking(db, caregiver, booking_id)
        except PlanNotAvailable:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return svc.visit_summary(db, caregiver, access)


# --- create, read, edit -----------------------------------------------------------------------------------------------

@router.post("/bookings/{booking_id}/care-plan", response_model=CarePlanOut, status_code=status.HTTP_201_CREATED,
             responses={**NO_ACCESS, **NURSE_ONLY,
                        409: {"description": "`care_plan_exists` (body has `plan_id`) or `client_not_identified`."},
                        422: {"description": "Validation, or `invalid_care_plan`."}})
def create_care_plan(booking_id: UUID, body: CarePlanCreate, current_user: User = Depends(get_current_caregiver),
                     db: Session = Depends(get_db)) -> Any:
    """Create the client's plan, blank or from a template (the template only fills what the body leaves out). A caregiver who
    is not a nurse may do this only from a template with `caregiver_can_use` (Elderly)."""
    caregiver = _caregiver(db, current_user)
    access = _booking_access(db, caregiver, booking_id)
    template = None
    if body.template_id is not None and not is_care_plan_author(db, caregiver):
        try:
            template = svc.get_template(db, body.template_id)
        except svc.TemplateNotFound as exc:
            raise _refuse(exc)
    _nurse(db, caregiver, template=template)
    try:
        plan = svc.create_plan(db, caregiver, access, body)
    except svc.CarePlanExists as exc:
        raise _refuse(exc, plan_id=str(exc.plan_id))
    except svc.CarePlanError as exc:
        raise _refuse(exc)
    return svc.build_plan(db, caregiver, access, plan)


@router.get("/care-plans/{plan_id}", response_model=CarePlanOut, responses=NO_ACCESS)
def get_care_plan(plan_id: UUID, current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """The full plan, visible while any of my live visits is for this client. A completed or archived plan stays visible
    as history. The assigned nurse can also read it for the 2 hours after the visit (to add a note): then the booking is
    completed, only `can_add_observation` can be true and `observations_close_at` says when it closes."""
    caregiver = _caregiver(db, current_user)
    plan, access = _plan_access(db, caregiver, plan_id, note_grace=True)
    return svc.build_plan(db, caregiver, access, plan)


@router.patch("/care-plans/{plan_id}", response_model=CarePlanOut,
              responses={**NO_ACCESS, **NURSE_ONLY, 409: {"description": "`version_conflict` (body has the current `plan`) "
                                                                         "or `plan_not_editable`."}})
def update_care_plan(plan_id: UUID, body: CarePlanPatch, current_user: User = Depends(get_current_caregiver),
                     db: Session = Depends(get_db)) -> Any:
    """Header fields, allergies, special instructions, and `status` to `completed` or `archived`. Needs the plan's
    `expected_version`."""
    caregiver = _caregiver(db, current_user)
    plan, access = _plan_access(db, caregiver, plan_id)
    _nurse(db, caregiver, plan=plan)
    try:
        plan = svc.update_plan(db, caregiver, plan_id, body)
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)
    return svc.build_plan(db, caregiver, access, plan)


# --- goals ------------------------------------------------------------------------------------------------------------

def _goal_access(db: Session, caregiver: Caregiver, goal_id: UUID) -> CarePlanGoal:
    goal = db.get(CarePlanGoal, goal_id)
    if goal is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    _plan_access(db, caregiver, goal.plan_id)
    return goal


def _goal_result(goal: CarePlanGoal, version: int) -> dict:
    return {"goal": svc.goal_out(goal), "plan_version": version}


@router.post("/care-plans/{plan_id}/goals", response_model=GoalWriteResult, status_code=status.HTTP_201_CREATED,
             responses={**NO_ACCESS, **NURSE_ONLY})
def add_goal(plan_id: UUID, body: GoalCreate, current_user: User = Depends(get_current_caregiver),
             db: Session = Depends(get_db)) -> Any:
    """Add a goal. `expected_version` is optional here: adding never overwrites anything."""
    caregiver = _caregiver(db, current_user)
    plan, _ = _plan_access(db, caregiver, plan_id)
    _nurse(db, caregiver, plan=plan)
    try:
        return _goal_result(*svc.add_goal(db, caregiver, plan_id, body))
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.patch("/care-plan-goals/{goal_id}", response_model=GoalWriteResult, responses={**NO_ACCESS, **NURSE_ONLY})
def update_goal(goal_id: UUID, body: GoalPatch, current_user: User = Depends(get_current_caregiver),
                db: Session = Depends(get_db)) -> Any:
    """Edit a goal, or mark it achieved or discontinued. Needs the plan's `expected_version`."""
    caregiver = _caregiver(db, current_user)
    goal = _goal_access(db, caregiver, goal_id)
    _nurse(db, caregiver, plan=db.get(CarePlan, goal.plan_id))
    plan_id = goal.plan_id
    try:
        return _goal_result(*svc.update_goal(db, caregiver, goal, body))
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.delete("/care-plan-goals/{goal_id}", response_model=GoalWriteResult, responses={**NO_ACCESS, **NURSE_ONLY})
def remove_goal(goal_id: UUID, expected_version: int = Query(ge=1), current_user: User = Depends(get_current_caregiver),
                db: Session = Depends(get_db)) -> Any:
    """Remove a goal: it is marked `discontinued` and kept. Needs the plan's `expected_version` as a query parameter."""
    caregiver = _caregiver(db, current_user)
    goal = _goal_access(db, caregiver, goal_id)
    _nurse(db, caregiver, plan=db.get(CarePlan, goal.plan_id))
    plan_id = goal.plan_id
    try:
        return _goal_result(*svc.remove_goal(db, caregiver, goal, expected_version))
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


# --- tasks: definitions (nurses), the day view and ticks (slice B2) ----------------------------------------------------

def _task_access(db: Session, caregiver: Caregiver, task_id: UUID) -> tuple[CarePlanTask, CarePlan, PlanAccess]:
    task = db.get(CarePlanTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    plan, access = _plan_access(db, caregiver, task.plan_id)
    return task, plan, access


def _task_result(task: CarePlanTask, version: int) -> dict:
    return {"task": tasks.task_out(task), "plan_version": version}


def _gone() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


@router.post("/care-plans/{plan_id}/tasks", response_model=TaskWriteResult, status_code=status.HTTP_201_CREATED,
             responses={**NO_ACCESS, **NURSE_ONLY})
def add_task(plan_id: UUID, body: TaskCreate, current_user: User = Depends(get_current_caregiver),
             db: Session = Depends(get_db)) -> Any:
    """Add a daily task to the plan. `expected_version` is optional here: adding never overwrites anything. The task is
    scheduled from today on (it never appears on earlier days)."""
    caregiver = _caregiver(db, current_user)
    plan, _ = _plan_access(db, caregiver, plan_id)
    _nurse(db, caregiver, plan=plan)
    try:
        return _task_result(*tasks.add_task(db, caregiver, plan_id, body))
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.patch("/care-plan-tasks/{task_id}", response_model=TaskWriteResult, responses={**NO_ACCESS, **NURSE_ONLY})
def update_task(task_id: UUID, body: TaskPatch, current_user: User = Depends(get_current_caregiver),
                db: Session = Depends(get_db)) -> Any:
    """Edit a task: title, slot, display time or days. Needs the plan's `expected_version`. A removed task is 404."""
    caregiver = _caregiver(db, current_user)
    task, plan, _ = _task_access(db, caregiver, task_id)
    _nurse(db, caregiver, plan=plan)
    plan_id = task.plan_id
    try:
        return _task_result(*tasks.update_task(db, caregiver, task, body))
    except svc.TaskRemoved:
        raise _gone()
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.delete("/care-plan-tasks/{task_id}", response_model=TaskWriteResult, responses={**NO_ACCESS, **NURSE_ONLY})
def remove_task(task_id: UUID, expected_version: int = Query(ge=1), current_user: User = Depends(get_current_caregiver),
                db: Session = Depends(get_db)) -> Any:
    """Remove a task from the plan: it stops being scheduled and leaves `tasks`; its ticks are kept. Needs the plan's
    `expected_version` as a query parameter."""
    caregiver = _caregiver(db, current_user)
    task, plan, _ = _task_access(db, caregiver, task_id)
    _nurse(db, caregiver, plan=plan)
    plan_id = task.plan_id
    try:
        return _task_result(*tasks.remove_task(db, caregiver, task, expected_version))
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.get("/care-plans/{plan_id}/tasks", response_model=TaskDay, responses=NO_ACCESS)
def get_task_day(plan_id: UUID, day: Optional[date] = Query(None, alias="date", description="YYYY-MM-DD; default today "
                                                                                             "(Africa/Lagos)."),
                 current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """The day view: the tasks due that day, grouped by slot, with who ticked each. Any day can be read; only today can be
    ticked (`can_tick`)."""
    caregiver = _caregiver(db, current_user)
    plan, access = _plan_access(db, caregiver, plan_id)
    return tasks.day_view(db, access, plan, day)


@router.put("/care-plan-tasks/{task_id}/completion", response_model=CompletionOut,
            responses={**NO_ACCESS,
                       409: {"description": "`visit_not_in_progress` or `plan_not_editable` (completed/archived plan)."},
                       422: {"description": "`task_date_not_today`, `task_not_scheduled`, or validation."}})
def set_completion(task_id: UUID, body: CompletionIn, current_user: User = Depends(get_current_caregiver),
                   db: Session = Depends(get_db)) -> Any:
    """Tick (`done: true`) or untick (`done: false`) a task. Idempotent: repeating a call changes nothing. Only for today
    (Africa/Lagos) and only during a visit of yours that is in progress. Any caregiver on the client may tick, not only a
    nurse. Unticking someone else's tick is allowed and recorded."""
    caregiver = _caregiver(db, current_user)
    task, _, access = _task_access(db, caregiver, task_id)
    try:
        return tasks.set_completion(db, caregiver, access, task, body.date, body.done)
    except svc.TaskRemoved:
        raise _gone()
    except svc.CarePlanError as exc:
        raise _refuse(exc)


# --- observations and progress (slice B2) -------------------------------------------------------------------------------

@router.get("/care-plans/{plan_id}/observations", response_model=ObservationList, responses=NO_ACCESS)
def list_observations(
    plan_id: UUID,
    before: Optional[datetime] = Query(None, description="Return notes older than this timestamp (the previous page's "
                                                         "`next_before`)."),
    before_id: Optional[UUID] = Query(None, description="With `before`: the previous page's `next_before_id`."),
    limit: int = Query(notes.DEFAULT_LIMIT, ge=1, le=notes.MAX_LIMIT),
    category: Optional[ObservationCategory] = Query(None, description="Only this category."),
    current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db),
) -> Any:
    """Visit notes, newest first. A completed plan keeps its notes as history."""
    caregiver = _caregiver(db, current_user)
    plan, _ = _plan_access(db, caregiver, plan_id, note_grace=True)
    if before is not None and before.tzinfo is not None:
        before = before.astimezone(timezone.utc).replace(tzinfo=None)
    return notes.list_observations(db, plan, before, before_id, limit, category)


@router.post("/care-plans/{plan_id}/observations", response_model=ObservationOut, status_code=status.HTTP_201_CREATED,
             responses={**NO_ACCESS, 200: {"description": "This `client_entry_id` was already saved: the stored note, nothing new."},
                        409: {"description": "`visit_not_in_progress`, `plan_not_editable` or `client_entry_id_reused`."},
                        422: {"description": "`addendum_target_invalid`, or the text limits."}})
def add_observation(plan_id: UUID, body: ObservationIn, response: Response,
                    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
                    current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """Add a note during a visit of yours that is in progress. Any caregiver on the client may, not only a nurse. The assigned
    **nurse** may also add one for 2 hours after the visit was completed (`VOICE_NOTE_POST_VISIT_GRACE_MINUTES`, the typed- and
    voice-note window); later it is the same 404 as any lost access. A note the phone wrote inside that window is also accepted
    when it syncs late (offline, judged by `client_created_at`, up to 72 h old). Notes cannot be edited or deleted: a
    correction or a continuation is a new note (`addendum_to_id`)."""
    caregiver = _caregiver(db, current_user)
    entry_id = offline.resolve_entry_id(body.client_entry_id, idempotency_key)
    try:
        plan, access = _plan_access(db, caregiver, plan_id, note_grace=True)
    except HTTPException:
        # No live visit and no grace any more. A retry of a note already saved still answers with it; a note the phone wrote
        # inside a closed visit's window is accepted late; anything else is the same 404 as any lost access.
        plan = db.get(CarePlan, plan_id)
        if plan is None:
            raise
        replay = notes.existing_note(db, caregiver, plan, body, entry_id)
        if replay is not None:
            response.status_code = status.HTTP_200_OK
            return replay
        if body.client_created_at is None:
            raise
        try:
            access = resolve_late_access_for_plan(db, caregiver, plan, body.client_created_at)
        except PlanNotAvailable:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    try:
        note, created = notes.add_observation(db, caregiver, access, plan, body, client_entry_id=entry_id)
    except svc.CarePlanError as exc:
        raise _refuse(exc)
    if not created:
        response.status_code = status.HTTP_200_OK
    return note


@router.api_route("/care-plans/{plan_id}/observations/{observation_id}", methods=["PUT", "PATCH", "DELETE"],
                  include_in_schema=False)
def refuse_observation_change(plan_id: UUID, observation_id: UUID, current_user: User = Depends(get_current_caregiver),
                              db: Session = Depends(get_db)) -> Any:
    """Saved visit notes are final: any edit or delete answers `409 entry_is_final`. **Access comes first**: a caregiver with no
    access to this plan gets the same 404 as every other plan route (the note itself is never looked up)."""
    _plan_access(db, _caregiver(db, current_user), plan_id, note_grace=True)
    raise offline.entry_is_final()


@router.get("/care-plans/{plan_id}/progress", response_model=Progress, responses=NO_ACCESS)
def get_progress(plan_id: UUID, current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    """View Progress: ticked / scheduled tasks over the days that had a visit for this client, day N of M, goal counts."""
    caregiver = _caregiver(db, current_user)
    plan, _ = _plan_access(db, caregiver, plan_id)
    return tasks.progress(db, plan)


# --- medications (slice B3): record only --------------------------------------------------------------------------------

def _medication_access(db: Session, caregiver: Caregiver, medication_id: UUID) -> CarePlanMedication:
    medication = db.get(CarePlanMedication, medication_id)
    if medication is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    _plan_access(db, caregiver, medication.plan_id)
    return medication


def _medication_result(medication: CarePlanMedication, version: int) -> dict:
    return {"medication": meds.medication_out(medication), "plan_version": version}


def _medication_doc(summary: str) -> str:
    """Every medication route carries the same notice in its OpenAPI description."""
    return f"{summary}\n\n**Not clinical advice.** {MEDICATION_NOTICE}"


@router.post("/care-plans/{plan_id}/medications", response_model=MedicationWriteResult, status_code=status.HTTP_201_CREATED,
             description=_medication_doc("Record a medicine the prescriber ordered. Any caregiver with a live visit for this "
                                         "client may; one who is not a nurse must send `supervisor_confirmed: true` (they "
                                         "liaised with the Clinical/Nursing Supervisor). `expected_version` is optional "
                                         "here: adding never overwrites anything. At most 40 active medications per plan. "
                                         "Every write is kept as a before/after revision."),
             responses={**NO_ACCESS, 409: {"description": "`plan_not_editable` (completed or archived plan)."},
                        422: {"description": "Validation, `supervisor_liaison_required` or `invalid_care_plan` (end before "
                                             "start, too many medications)."}})
def add_medication(plan_id: UUID, body: MedicationCreate, background_tasks: BackgroundTasks,
                   current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    caregiver = _caregiver(db, current_user)
    _plan_access(db, caregiver, plan_id)
    try:
        result = _medication_result(*meds.add_medication(db, caregiver, plan_id, body))
        medication_ai_check.schedule(background_tasks, plan_id)
        return result
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.patch("/care-plan-medications/{medication_id}", response_model=MedicationWriteResult,
              description=_medication_doc("Edit a medication. Any caregiver with a live visit for this client may; one who is "
                                          "not a nurse must send `supervisor_confirmed: true`. Only the fields sent change; "
                                          "optional fields accept null to clear. Needs the plan's `expected_version`. A "
                                          "stopped medication cannot be edited. The change is kept as a before/after "
                                          "revision."),
              responses={**NO_ACCESS,
                         409: {"description": "`version_conflict` (body has the current `plan`), `plan_not_editable` or "
                                              "`medication_stopped`."},
                         422: {"description": "Validation, `supervisor_liaison_required` or `invalid_care_plan` (end before "
                                              "start)."}})
def update_medication(medication_id: UUID, body: MedicationPatch, background_tasks: BackgroundTasks,
                      current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    caregiver = _caregiver(db, current_user)
    medication = _medication_access(db, caregiver, medication_id)
    plan_id = medication.plan_id
    try:
        result = _medication_result(*meds.update_medication(db, caregiver, medication, body))
        medication_ai_check.schedule(background_tasks, plan_id)
        return result
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)


@router.post("/care-plan-medications/{medication_id}/stop", response_model=MedicationWriteResult,
             description=_medication_doc("Stop a medication (nurses only): `status` becomes `stopped` and `stopped_at` is set. "
                                         "The medication stays on the plan as history and is never deleted. Needs the plan's "
                                         "`expected_version`. Stopping a stopped medication changes nothing."),
             responses={**NO_ACCESS, **NURSE_ONLY,
                        409: {"description": "`version_conflict` (body has the current `plan`) or `plan_not_editable`."}})
def stop_medication(medication_id: UUID, body: MedicationStop, background_tasks: BackgroundTasks,
                    current_user: User = Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Any:
    caregiver = _caregiver(db, current_user)
    medication = _medication_access(db, caregiver, medication_id)
    _nurse(db, caregiver)
    plan_id = medication.plan_id
    try:
        result = _medication_result(*meds.stop_medication(db, caregiver, medication, body.expected_version))
        medication_ai_check.schedule(background_tasks, plan_id)
        return result
    except svc.VersionConflict as exc:
        raise _conflict(db, caregiver, plan_id, exc)
    except svc.CarePlanError as exc:
        raise _refuse(exc)
