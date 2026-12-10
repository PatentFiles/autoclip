"""REST API routers for the desktop service."""

from __future__ import annotations

from fastapi import APIRouter

from . import (
    applications,
    batches,
    channel_catalog,
    channel_monitor,
    cinema,
    clips,
    companion,
    deliveries,
    direct,
    direct_reddit,
    direct_threads,
    direct_tiktok,
    direct_x,
    google,
    jobs,
    music_videos,
    podcast_brand,
    podcasts,
    publishing,
    restyle,
    rewards,
    settings,
    social,
    sources,
    studio,
    vault,
)

__all__ = ["api_router", "channel_monitor"]

api_router = APIRouter()
# Channel monitoring decorates the same router as the catalog.
for router in (
    sources.router,
    jobs.router,
    clips.router,
    companion.router,
    settings.router,
    batches.router,
    applications.router,
    cinema.router,
    music_videos.router,
    vault.router,
    podcasts.router,
    podcast_brand.router,
    restyle.router,
    publishing.router,
    studio.router,
    google.router,
    social.router,
    deliveries.router,
    rewards.router,
    channel_catalog.router,
    direct.router,
    direct.callback_router,
    direct_tiktok.router,
    direct_tiktok.callback_router,
    direct_reddit.router,
    direct_x.router,
    direct_threads.router,
):
    api_router.include_router(router)
