import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Routes to be included
from app.api.routes import auth
from app.api.routes import investigations
from app.api.routes import sketches
from app.api.routes import enrichers
from app.api.routes import flows
from app.api.routes import events
from app.api.routes import analysis
from app.api.routes import chat
from app.api.routes import scan
from app.api.routes import keys
from app.api.routes import types
from app.api.routes import custom_types
from app.api.routes import collections
from app.api.routes import enricher_templates
from app.api.routes import evidence
from app.api.routes import investigation_records
from app.api.routes import relationship_classifications
from app.api.routes import activity
from app.api.routes import exclusions
from app.api.routes import commands
from app.api.routes import obsidian_export
from app.api.routes import media
from app.api.routes import lineage
from app.api.routes import provenance
from app.api.routes import search
from app.api.routes import undo
from app.api.routes import global_entities
from app.api.routes import pathfinding
from app.api.routes import reports
from app.api.routes import watchlists
from app.api.routes import address_verdict

# Comma-separated list of allowed origins, e.g. "https://app.example.com,https://staging.example.com"
# Falls back to localhost dev origin when unset. Never use "*" with allow_credentials=True.
origins = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",")
    if o.strip()
]


app = FastAPI(ignore_trailing_slash=True, redirect_slashes=False)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health():
    """Health check endpoint for Docker healthcheck"""
    return {"status": "ok"}


app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(sketches.router, prefix="/api/sketches", tags=["sketches"])
app.include_router(
    investigations.router, prefix="/api/investigations", tags=["investigations"]
)
app.include_router(enrichers.router, prefix="/api/enrichers", tags=["enrichers"])
app.include_router(flows.router, prefix="/api/flows", tags=["flows"])
app.include_router(events.router, prefix="/api/events", tags=["events"])
app.include_router(analysis.router, prefix="/api/analyses", tags=["analyses"])
app.include_router(chat.router, prefix="/api/chats", tags=["chats"])
app.include_router(scan.router, prefix="/api/scans", tags=["scans"])
app.include_router(keys.router, prefix="/api/keys", tags=["keys"])
app.include_router(types.router, prefix="/api/types", tags=["types"])
app.include_router(custom_types.router, prefix="/api/custom-types", tags=["custom-types"])
app.include_router(enricher_templates.router, prefix="/api/enrichers/templates", tags=["enricher-templates"])
app.include_router(
    collections.router,
    prefix="/api/sketches/{sketch_id}/collections",
    tags=["collections"],
)
app.include_router(
    evidence.router,
    prefix="/api/sketches/{sketch_id}/evidence",
    tags=["evidence"],
)
app.include_router(
    relationship_classifications.router,
    prefix="/api/sketches/{sketch_id}/relationship-classifications",
    tags=["relationship-classifications"],
)
app.include_router(
    investigation_records.router,
    prefix="/api/sketches/{sketch_id}",
    tags=["investigation-records"],
)
app.include_router(
    activity.router,
    prefix="/api/sketches",
    tags=["activity"],
)
app.include_router(
    exclusions.router,
    prefix="/api/sketches",
    tags=["exclusions"],
)
app.include_router(
    commands.router,
    prefix="/api/sketches",
    tags=["sketch-commands"],
)
app.include_router(
    obsidian_export.router,
    prefix="/api/sketches",
    tags=["obsidian-export"],
)
app.include_router(
    media.router,
    prefix="/api/media",
    tags=["media"],
)
app.include_router(
    lineage.router,
    prefix="/api/sketches",
    tags=["lineage"],
)
app.include_router(
    provenance.router,
    prefix="/api/sketches",
    tags=["provenance"],
)
app.include_router(
    undo.router,
    prefix="/api/sketches",
    tags=["undo"],
)
app.include_router(
    search.router,
    prefix="/api/search",
    tags=["search"],
)

app.include_router(
    global_entities.router,
    prefix="/api/global-entities",
    tags=["global-entities"],
)
app.include_router(
    pathfinding.router,
    prefix="/api/sketches",
    tags=["pathfinding"],
)
app.include_router(
    reports.router,
    prefix="/api/sketches",
    tags=["reports"],
)
app.include_router(
    watchlists.router,
    prefix="/api/watchlists",
    tags=["watchlists"],
)

app.include_router(
    address_verdict.router,
    prefix="/api/sketches",
    tags=["address-verdict"],
)
