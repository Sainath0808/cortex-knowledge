"""Admin endpoints: usage/cost dashboards and eval history. Admin-only."""
from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ai.evals.run_evals import load_golden, normalize_document_title
from app.api.deps import DB, CurrentUser, require_role
from app.core.exceptions import Conflict, InvalidRequest, ServiceUnavailable
from app.core.logging import get_logger
from app.db.models import Document, DocumentStatus, EvalRun, UserRole
from app.db.repositories.usage import usage_summary
from app.schemas.api import EvaluationStartRequest
from app.workers.queue import enqueue_evaluation

router = APIRouter(dependencies=[require_role(UserRole.admin)])
logger = get_logger(__name__)


@router.get("/usage")
async def get_usage(days: int = Query(default=7, ge=1, le=365)):
    """LLM usage grouped by operation and model: calls, tokens, cost, latency."""
    return await usage_summary(days=days)


@router.get("/evals")
async def list_eval_runs(user: CurrentUser, db: DB, limit: int = Query(default=20, ge=1, le=100)):
    result = await db.execute(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(limit))
    return [
        {
            "id": str(r.id),
            "kind": r.kind,
            "metrics": r.metrics,
            "dataset_size": r.dataset_size,
            "status": r.status,
            "error": r.error,
            "is_own": r.owner_id == user.id,
            "created_at": r.created_at.isoformat(),
        }
        for r in result.scalars()
    ]


@router.get("/evals/dataset")
async def evaluation_dataset(user: CurrentUser, db: DB):
    cases = load_golden()
    if not cases:
        raise InvalidRequest("The sample evaluation dataset is empty.")
    required = sorted({title for case in cases for title in case["relevant_docs"]})
    result = await db.execute(
        select(Document.title).where(
            Document.owner_id == user.id,
            Document.status == DocumentStatus.ready,
        )
    )
    ready = {normalize_document_title(title) for title in result.scalars()}
    return {
        "name": "Built-in sample",
        "dataset_size": len(cases),
        "required_documents": required,
        "missing_documents": [
            title for title in required if normalize_document_title(title) not in ready
        ],
    }


@router.post("/evals", status_code=202)
async def start_evaluation(payload: EvaluationStartRequest, user: CurrentUser, db: DB):
    dataset = await evaluation_dataset(user, db)
    if dataset["missing_documents"]:
        raise InvalidRequest(
            "Index the required sample documents before running this evaluation: "
            + ", ".join(dataset["missing_documents"])
        )
    owner_id = user.id
    run = EvalRun(
        owner_id=owner_id,
        kind=payload.kind,
        status="pending",
        metrics={},
        dataset_size=dataset["dataset_size"],
    )
    db.add(run)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        active = await db.scalar(
            select(EvalRun.id).where(
                EvalRun.owner_id == owner_id,
                EvalRun.status.in_(("pending", "running")),
            )
        )
        if active:
            raise Conflict("An evaluation is already running for this account.") from None
        raise

    try:
        await enqueue_evaluation(str(run.id))
    except Exception as exc:
        logger.exception("evaluation_enqueue_failed", evaluation_id=str(run.id))
        run.status = "failed"
        run.error = "Could not queue the evaluation. Check the worker and Redis."
        await db.commit()
        raise ServiceUnavailable(run.error) from exc
    return {"id": str(run.id), "status": run.status}
