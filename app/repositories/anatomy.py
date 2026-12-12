"""3D model versions for the admin (DATA_MODEL `anatomy_bodies`, `anatomy_models`, `anatomy_meshes`,
`anatomy_model_structures`, `anatomy_no_mesh_decisions`). Every write first locks the body's row, so one
body's versions change one request at a time."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalogue import (
    AnatomicalMuscle,
    AnatomyBody,
    AnatomyMesh,
    AnatomyModel,
    AnatomyModelStructure,
    AnatomyNoMeshDecision,
    MediaFile,
)


async def lock_body(session: AsyncSession, body: str) -> AnatomyBody | None:
    query = select(AnatomyBody).where(AnatomyBody.body == body).with_for_update()
    return await session.scalar(query.execution_options(populate_existing=True))


async def last_versions(session: AsyncSession) -> dict[str, int]:
    return {
        body: last for body, last in await session.execute(select(AnatomyBody.body, AnatomyBody.last_version))
    }


async def versions(session: AsyncSession, bodies: Sequence[str]) -> Sequence[Row[AnatomyModel, int, str]]:
    """(model, its GLB's size and name or None) for every version of these bodies, oldest first."""
    query = (
        select(AnatomyModel, MediaFile.size_bytes, MediaFile.file_name)
        .outerjoin(MediaFile, MediaFile.id == AnatomyModel.glb_file_id)
        .where(AnatomyModel.body.in_(bodies))
        .order_by(AnatomyModel.body, AnatomyModel.version)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(query)).all()


async def meshes(
    session: AsyncSession, model_ids: Sequence[uuid.UUID]
) -> Sequence[Row[uuid.UUID, str, str | None, str | None, str | None, str]]:
    """(model_id, mesh_name, side, layer, category, muscle key or None) in each file's order."""
    query = (
        select(
            AnatomyMesh.model_id,
            AnatomyMesh.mesh_name,
            AnatomyMesh.side,
            AnatomyMesh.layer,
            AnatomyMesh.category,
            AnatomicalMuscle.key,
        )
        .outerjoin(AnatomyModelStructure, AnatomyModelStructure.mesh_id == AnatomyMesh.id)
        .outerjoin(AnatomicalMuscle, AnatomicalMuscle.id == AnatomyModelStructure.muscle_id)
        .where(AnatomyMesh.model_id.in_(model_ids))
        .order_by(AnatomyMesh.model_id, AnatomyMesh.position)
    )
    return (await session.execute(query)).all()


async def decisions(
    session: AsyncSession, model_ids: Sequence[uuid.UUID]
) -> Sequence[Row[uuid.UUID, str, list[str], bool]]:
    """(model_id, muscle key, mesh_names, partial) of the "no mesh" decisions."""
    query = (
        select(
            AnatomyNoMeshDecision.model_id,
            AnatomicalMuscle.key,
            AnatomyNoMeshDecision.mesh_names,
            AnatomyNoMeshDecision.partial,
        )
        .join(AnatomicalMuscle, AnatomicalMuscle.id == AnatomyNoMeshDecision.muscle_id)
        .where(AnatomyNoMeshDecision.model_id.in_(model_ids))
        .order_by(AnatomicalMuscle.key)
    )
    return (await session.execute(query)).all()


async def muscle_ids(session: AsyncSession) -> dict[str, uuid.UUID]:
    return {key: id_ for key, id_ in await session.execute(select(AnatomicalMuscle.key, AnatomicalMuscle.id))}


async def mesh_ids(session: AsyncSession, model_id: uuid.UUID) -> dict[str, uuid.UUID]:
    query = select(AnatomyMesh.mesh_name, AnatomyMesh.id).where(AnatomyMesh.model_id == model_id)
    return {name: id_ for name, id_ in await session.execute(query)}


async def add_model(session: AsyncSession, **values: Any) -> AnatomyModel:
    model = AnatomyModel(**values)
    session.add(model)
    await session.flush()
    return model


async def add_file(session: AsyncSession, **values: Any) -> MediaFile:
    file = MediaFile(**values)
    session.add(file)
    await session.flush()
    return file


async def add_meshes(session: AsyncSession, rows: list[dict[str, Any]]) -> dict[str, uuid.UUID]:
    """One INSERT for a version's manifest; returns each name's id."""
    inserted = await session.execute(
        insert(AnatomyMesh).values(rows).returning(AnatomyMesh.mesh_name, AnatomyMesh.id)
    )
    return {name: id_ for name, id_ in inserted}


async def replace_mapping(
    session: AsyncSession, model_id: uuid.UUID, pairs: list[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    """The version's whole mesh → muscle mapping: (mesh id, muscle id) pairs."""
    await session.execute(delete(AnatomyModelStructure).where(AnatomyModelStructure.model_id == model_id))
    if pairs:
        rows = [{"model_id": model_id, "mesh_id": mesh, "muscle_id": muscle} for mesh, muscle in pairs]
        await session.execute(insert(AnatomyModelStructure).values(rows))


async def save_decision(session: AsyncSession, **values: Any) -> None:
    statement = insert(AnatomyNoMeshDecision).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=["model_id", "muscle_id"],
        set_={
            "mesh_names": statement.excluded.mesh_names,
            "partial": statement.excluded.partial,
            "decided_by": statement.excluded.decided_by,
            "decided_at": statement.excluded.decided_at,
        },
    )
    await session.execute(statement)


async def delete_model(session: AsyncSession, model_id: uuid.UUID) -> str | None:
    """Deletes a version (its manifest, mapping, decisions and file row cascade); returns its file's object
    key."""
    object_key = await session.scalar(
        select(MediaFile.object_key).where(MediaFile.anatomy_model_id == model_id)
    )
    await session.execute(delete(AnatomyModel).where(AnatomyModel.id == model_id))
    return object_key


async def model(session: AsyncSession, body: str, version: int) -> AnatomyModel | None:
    query = select(AnatomyModel).where(AnatomyModel.body == body, AnatomyModel.version == version)
    return await session.scalar(query.execution_options(populate_existing=True))
