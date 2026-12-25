from fastapi import APIRouter, Depends
from app.core.route_permissions import authorize_registered_route
from app.service.analyst.access import bind_analysis_scope

from app.api.v1.endpoints import (
    action,
    alert,
    auth,
    agent,
    annotation,
    article,
    embedding,
    evidence,
    studio, metrics, component_lab,
    files,
    forum,
    highlight,
    overview,
    platform,
    post,
    message,
    search,
    system,
    system_config,
    timeline,
    wiki,
)

api_router = APIRouter(dependencies=[Depends(authorize_registered_route)])

api_router.include_router(action.router)
api_router.include_router(alert.router)
api_router.include_router(annotation.router)
api_router.include_router(article.router)
api_router.include_router(files.router)
api_router.include_router(forum.router)
api_router.include_router(post.router)
api_router.include_router(message.router)
api_router.include_router(highlight.router)
api_router.include_router(platform.router)
api_router.include_router(search.router)
api_router.include_router(overview.router)
api_router.include_router(agent.router, dependencies=[Depends(bind_analysis_scope)])
api_router.include_router(embedding.router)
api_router.include_router(timeline.router)
api_router.include_router(auth.router)
api_router.include_router(system.router)
api_router.include_router(system_config.router)
api_router.include_router(wiki.router)
api_router.include_router(evidence.router)
api_router.include_router(studio.router, dependencies=[Depends(bind_analysis_scope)])
api_router.include_router(metrics.router, dependencies=[Depends(bind_analysis_scope)])
api_router.include_router(component_lab.router)
