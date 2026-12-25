"""The person's own documents, added to an investigation as sources."""

from __future__ import annotations

from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_db
from src.repositories.job_repository import JobRepository
from src.services import document_service

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("", summary="Add a PDF or text file as a source")
async def add_document(request: Request) -> dict:
    """The file is the request body; its name comes in the X-File-Name header."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > document_service.MAX_BYTES:
            raise HTTPException(413, "This file is larger than 40 MB.")
    name = unquote(request.headers.get("x-file-name", ""))
    try:
        return await document_service.add(name, bytes(body))
    except document_service.DocumentError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/{document_id}", summary="Name and size of an added document")
async def get_document(document_id: str) -> dict:
    document = document_service.load(document_id)
    if not document:
        raise HTTPException(404, "This document is no longer on this computer.")
    return document_service.summary(document)


@router.delete("/{document_id}", summary="Forget a document no investigation uses")
async def forget_document(document_id: str, db: AsyncSession = Depends(get_db)) -> dict:
    if document_id in await JobRepository(db).documents_in_use():
        return {"message": "Kept, because an investigation in the library uses it"}
    document_service.forget(document_id)
    return {"message": "Document removed"}
