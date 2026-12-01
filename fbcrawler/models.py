"""Output schema. Every record keeps raw strings next to parsed numbers, so nothing is lost in parsing."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

SCHEMA_VERSION = "1.0"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class MediaRef(BaseModel):
    kind: str                         # image | video | audio
    id: str | None = None
    url: str | None = None            # remote CDN URL (expires after a while)
    width: int | None = None
    height: int | None = None
    local_path: str | None = None     # filled by the media downloader
    sha256: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class Count(BaseModel):
    value: int | None = None          # parsed number, e.g. 86000
    raw: str | None = None            # as Facebook showed it, e.g. "86K followers"


class AboutField(BaseModel):
    field_type: str | None = None     # bio, category, email, website, gender, ...
    title: str | None = None          # main text of the field
    items: list[str] = Field(default_factory=list)   # extra lines (labels, sub-text)
    link_url: str | None = None


class AboutSection(BaseModel):
    collection: str                   # Intro, Category, Contact info, ...
    collection_url: str | None = None
    section_type: str | None = None
    title: str | None = None
    fields: list[AboutField] = Field(default_factory=list)


class Profile(BaseModel):
    schema_version: str = SCHEMA_VERSION
    user_id: str | None = None
    username: str | None = None
    name: str | None = None
    url: str | None = None
    source_url: str | None = None     # the URL we were given
    alternate_name: str | None = None
    gender: str | None = None
    is_verified: bool | None = None
    is_professional_mode: bool | None = None
    bio: str | None = None
    intro: list[dict[str, Any]] = Field(default_factory=list)   # header context items (category, links...)
    followers: Count = Field(default_factory=Count)
    following: Count = Field(default_factory=Count)
    friends: Count = Field(default_factory=Count)
    likes: Count = Field(default_factory=Count)
    social_context: list[str] = Field(default_factory=list)     # every raw line, e.g. "86K followers"
    profile_picture: MediaRef | None = None
    cover_photo: MediaRef | None = None
    tabs: list[dict[str, Any]] = Field(default_factory=list)
    about: list[AboutSection] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    scraped_at: str = Field(default_factory=now_iso)


class Author(BaseModel):
    id: str | None = None
    name: str | None = None
    url: str | None = None


class Post(BaseModel):
    schema_version: str = SCHEMA_VERSION
    post_id: str | None = None        # numeric post id
    story_id: str | None = None       # Facebook's internal story node id
    url: str | None = None
    type: str = "status"              # status | photo | video | reel | share | link
    author: Author | None = None
    created_at: str | None = None     # ISO 8601 UTC
    creation_time: int | None = None  # unix seconds (raw)
    text: str | None = None
    hashtags: list[str] = Field(default_factory=list)
    media: list[MediaRef] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    reactions: Count = Field(default_factory=Count)
    reaction_breakdown: dict[str, int] = Field(default_factory=dict)   # {"Like": 173, "Haha": 16}
    comments: Count = Field(default_factory=Count)
    shares: Count = Field(default_factory=Count)
    views: Count = Field(default_factory=Count)
    shared_post: dict[str, Any] | None = None
    video_id: str | None = None       # for reels / videos
    title: str | None = None          # video title (Videos tab)
    duration: float | None = None     # seconds
    cursor: str | None = None         # feed cursor right after this post (used for resume)
    section: str = "posts"
    scraped_at: str = Field(default_factory=now_iso)
