from unittest.mock import AsyncMock

import pytest
from app.core.security import create_token
from app.db.models import Document, DocumentStatus, EvalRun, User, UserRole
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker


def headers(user):
    return {"Authorization": f"Bearer {create_token(user.id, user.role.value, 'access')}"}


async def add_user(db_session, email, role):
    user = User(email=email, hashed_password="hash", role=role)
    db_session.add(user)
    await db_session.commit()
    return user


async def add_sample_documents(db_session, user):
    from ai.evals.run_evals import load_golden

    titles = {title for case in load_golden() for title in case["relevant_docs"]}
    db_session.add_all(
        [
            Document(
                owner_id=user.id,
                title=f"{title}.pdf",
                source_type="pdf",
                status=DocumentStatus.ready,
            )
            for title in titles
        ]
    )
    await db_session.commit()


async def test_dataset_readiness_is_scoped_to_admin(client, db_session):
    admin = await add_user(db_session, "admin@test.com", UserRole.admin)
    other = await add_user(db_session, "member@test.com", UserRole.member)
    await add_sample_documents(db_session, other)

    denied = await client.get("/api/v1/admin/evals/dataset", headers=headers(other))
    assert denied.status_code == 403
    dataset = await client.get("/api/v1/admin/evals/dataset", headers=headers(admin))
    assert dataset.status_code == 200
    assert dataset.json()["dataset_size"] == 6
    assert set(dataset.json()["missing_documents"]) == set(dataset.json()["required_documents"])
    response = await client.post(
        "/api/v1/admin/evals", headers=headers(admin), json={"kind": "retrieval"}
    )
    assert response.status_code == 400
    assert "Index the required sample documents" in response.json()["detail"]


async def test_start_evaluation_and_reject_duplicate(client, db_session, monkeypatch):
    admin = await add_user(db_session, "admin@test.com", UserRole.admin)
    member = await add_user(db_session, "member@test.com", UserRole.member)
    await add_sample_documents(db_session, admin)
    admin_headers = headers(admin)
    enqueue = AsyncMock()
    monkeypatch.setattr("app.api.v1.admin.enqueue_evaluation", enqueue)

    dataset = await client.get("/api/v1/admin/evals/dataset", headers=headers(admin))
    assert dataset.json()["missing_documents"] == []
    denied = await client.post(
        "/api/v1/admin/evals", headers=headers(member), json={"kind": "retrieval"}
    )
    assert denied.status_code == 403
    invalid = await client.post(
        "/api/v1/admin/evals",
        headers=headers(admin),
        json={"kind": "retrieval", "owner_id": str(member.id)},
    )
    assert invalid.status_code == 422

    response = await client.post(
        "/api/v1/admin/evals", headers=headers(admin), json={"kind": "retrieval"}
    )
    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    enqueue.assert_awaited_once_with(response.json()["id"])
    run = await db_session.scalar(select(EvalRun).where(EvalRun.owner_id == admin.id))
    assert run.status == "pending"
    assert run.dataset_size == 6
    duplicate = await client.post(
        "/api/v1/admin/evals", headers=headers(admin), json={"kind": "full"}
    )
    assert duplicate.status_code == 409
    history = await client.get("/api/v1/admin/evals", headers=admin_headers)
    assert history.json()[0]["is_own"] is True
    assert history.json()[0]["status"] == "pending"


async def test_enqueue_failure_records_failed_job(client, db_session, monkeypatch):
    admin = await add_user(db_session, "admin@test.com", UserRole.admin)
    await add_sample_documents(db_session, admin)
    monkeypatch.setattr(
        "app.api.v1.admin.enqueue_evaluation", AsyncMock(side_effect=RuntimeError("Redis down"))
    )

    response = await client.post(
        "/api/v1/admin/evals", headers=headers(admin), json={"kind": "retrieval"}
    )
    assert response.status_code == 503
    run = await db_session.scalar(select(EvalRun).where(EvalRun.owner_id == admin.id))
    assert run.status == "failed"
    assert "Could not queue" in run.error


@pytest.mark.parametrize(
    ("kind", "initial_status", "fails"),
    [("retrieval", "pending", False), ("full", "running", False), ("full", "pending", True)],
)
async def test_worker_updates_evaluation_status(
    db_session, monkeypatch, kind, initial_status, fails
):
    from app.workers.worker import run_evaluation

    admin = await add_user(db_session, "admin@test.com", UserRole.admin)
    run = EvalRun(
        owner_id=admin.id, kind=kind, status=initial_status, metrics={}, dataset_size=1
    )
    db_session.add(run)
    await db_session.commit()
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr("app.db.session.async_session_factory", factory)
    monkeypatch.setattr("ai.evals.run_evals.load_golden", lambda: [{"query": "q"}])
    evaluate = AsyncMock(
        side_effect=RuntimeError("provider failed") if fails else None,
        return_value={"mrr": 1.0},
    )
    monkeypatch.setattr("ai.evals.run_evals.evaluate", evaluate)

    if fails:
        with pytest.raises(RuntimeError, match="provider failed"):
            await run_evaluation({}, str(run.id))
    else:
        await run_evaluation({}, str(run.id))
    await db_session.refresh(run)
    evaluate.assert_awaited_once_with(
        [{"query": "q"}], admin.id, skip_generation=kind == "retrieval"
    )
    assert run.status == ("failed" if fails else "completed")
    if fails:
        assert run.error == "Evaluation failed. Check the worker logs."
    else:
        assert run.metrics == {"mrr": 1.0}
