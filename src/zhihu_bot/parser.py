from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class EventCategory(StrEnum):
    ORIGIN = "origin"
    INTERACTION = "interaction"


class SubscriptionMode(StrEnum):
    ORIGIN = "origin"  # 仅原创发布 (默认)
    ALL = "all"  # 全动态 (含对他人内容的赞同/收藏/关注)


ORIGIN_VERBS: frozenset[str] = frozenset(
    {
        "MEMBER_ANSWER_QUESTION",
        "ANSWER_CREATE",
        "MEMBER_CREATE_PIN",
        "PIN_CREATE",
        "MEMBER_REPIN",
        "MEMBER_CREATE_ARTICLE",
        "ARTICLE_CREATE",
        "MEMBER_ASK_QUESTION",
        "QUESTION_CREATE",
        "MEMBER_CREATE_ZVIDEO",
        "MEMBER_PUBLISH_ZVIDEO",
        "ZVIDEO_CREATE",
    }
)

ORIGIN_ACTION_PREFIXES: tuple[str, ...] = (
    "回答了",
    "发布了",
    "发表了",
    "添加了问题",
    "提出了问题",
    "转发了想法",
)

ACTION_TEXT_BY_VERB: dict[str, str] = {
    "MEMBER_ANSWER_QUESTION": "回答了问题",
    "MEMBER_CREATE_PIN": "发布了想法",
    "MEMBER_REPIN": "转发了想法",
    "MEMBER_CREATE_ARTICLE": "发表了文章",
    "MEMBER_ASK_QUESTION": "提出了问题",
    "MEMBER_VOTEUP_ANSWER": "赞同了回答",
    "MEMBER_VOTEUP_ARTICLE": "赞同了文章",
    "MEMBER_VOTE_PIN": "赞同了想法",
}


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_BR_RE = re.compile(r"<\s*(?:br|p|/p|div|/div|li)\b[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_IMG_SRC_RE = re.compile(r'<img\b[^>]*?\bsrc=["\'](https?://[^"\']+)["\']', re.IGNORECASE)
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")


def strip_html_to_text(raw_html: str) -> str:
    """Converts Zhihu rich HTML snippet into clean readable plain text."""
    if not raw_html:
        return ""
    text = _BR_RE.sub("\n", raw_html)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [_MULTI_SPACE_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    cleaned_lines: list[str] = []
    for ln in lines:
        if ln:
            cleaned_lines.append(ln)
        elif cleaned_lines and cleaned_lines[-1] != "":
            cleaned_lines.append("")
    result = "\n".join(cleaned_lines).strip()
    return _MULTI_NL_RE.sub("\n\n", result)


def truncate_text(text: str, max_chars: int = 280) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _is_valid_content_image(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    lowered = url.lower()
    return "equation?" not in lowered and not lowered.endswith(".svg")


def extract_html_images(raw_html: str) -> list[str]:
    if not raw_html:
        return []
    urls: list[str] = []
    for match in _IMG_SRC_RE.finditer(raw_html):
        candidate = html.unescape(match.group(1).strip())
        if _is_valid_content_image(candidate) and candidate not in urls:
            urls.append(candidate)
    return urls


@dataclass(slots=True)
class FeedEvent:
    event_id: str
    member_id: str
    author_name: str
    verb: str
    action_text: str
    category: EventCategory
    target_type: str
    target_id: str
    target_key: str
    target_author_id: str
    is_self_interaction: bool
    is_sticky: bool
    created_time: int
    title: str
    excerpt: str
    url: str
    images: list[str] = field(default_factory=list)


def classify_activity(verb: str, action_text: str) -> EventCategory:
    if verb in ORIGIN_VERBS:
        return EventCategory.ORIGIN
    if any(action_text.startswith(prefix) for prefix in ORIGIN_ACTION_PREFIXES):
        return EventCategory.ORIGIN
    return EventCategory.INTERACTION


def _extract_pin_details(target: dict[str, Any], *, _depth: int = 0) -> tuple[str, list[str]]:
    text_parts: list[str] = []
    images: list[str] = []
    blocks = target.get("content")
    if isinstance(blocks, list):
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "")
            if btype == "text":
                raw = str(blk.get("own_text") or blk.get("content") or "")
                cleaned = strip_html_to_text(raw)
                if cleaned:
                    text_parts.append(cleaned)
            elif btype == "image":
                img_url = str(blk.get("original_url") or blk.get("url") or "").strip()
                if _is_valid_content_image(img_url) and img_url not in images:
                    images.append(img_url)
            elif btype == "video":
                thumb = str(blk.get("thumbnail") or "").strip()
                if _is_valid_content_image(thumb) and thumb not in images:
                    images.append(thumb)
            elif btype == "link":
                link_title = strip_html_to_text(str(blk.get("title") or ""))
                if link_title:
                    text_parts.append(link_title)

    if not text_parts:
        fallback_html = str(target.get("content_html") or target.get("excerpt_title") or "")
        cleaned = strip_html_to_text(fallback_html)
        if cleaned:
            text_parts.append(cleaned)
        for img in extract_html_images(fallback_html):
            if img not in images:
                images.append(img)

    origin_pin = target.get("origin_pin")
    if _depth < 2 and isinstance(origin_pin, dict):
        orig_author_obj = origin_pin.get("author")
        orig_author = (
            str(orig_author_obj.get("name") or "原作者")
            if isinstance(orig_author_obj, dict)
            else "原作者"
        )
        orig_text, orig_imgs = _extract_pin_details(origin_pin, _depth=_depth + 1)
        if orig_text:
            text_parts.append(f"转发 @{orig_author}：{truncate_text(orig_text, 120)}")
        for img in orig_imgs:
            if img not in images:
                images.append(img)

    return "\n\n".join(text_parts).strip(), images


def _extract_target_content(target: dict[str, Any]) -> tuple[str, str, str, list[str]]:
    ttype = str(target.get("type") or "unknown")
    tid = str(target.get("id") or "")
    images: list[str] = []

    if ttype == "answer":
        question_raw = target.get("question")
        question = question_raw if isinstance(question_raw, dict) else {}
        qid = str(question.get("id") or "")
        title = strip_html_to_text(str(question.get("title") or ""))
        raw_body = str(
            target.get("content") or target.get("excerpt_new") or target.get("excerpt") or ""
        )
        excerpt = strip_html_to_text(
            str(target.get("excerpt_new") or target.get("excerpt") or raw_body)
        )
        thumb = str(target.get("thumbnail") or "").strip()
        if _is_valid_content_image(thumb):
            images.append(thumb)
        for img in extract_html_images(raw_body):
            if img not in images:
                images.append(img)
        url = (
            f"https://www.zhihu.com/question/{qid}/answer/{tid}"
            if qid
            else f"https://www.zhihu.com/answer/{tid}"
        )
        return title, truncate_text(excerpt, 300), url, images

    if ttype == "pin":
        pin_text, pin_images = _extract_pin_details(target)
        url = f"https://www.zhihu.com/pin/{tid}"
        return "", truncate_text(pin_text, 360), url, pin_images

    if ttype == "article":
        title = strip_html_to_text(str(target.get("title") or ""))
        raw_body = str(
            target.get("content") or target.get("excerpt_new") or target.get("excerpt") or ""
        )
        excerpt = strip_html_to_text(
            str(target.get("excerpt_new") or target.get("excerpt") or raw_body)
        )
        cover = str(target.get("image_url") or "").strip()
        if _is_valid_content_image(cover):
            images.append(cover)
        for img in extract_html_images(raw_body):
            if img not in images:
                images.append(img)
        url = f"https://zhuanlan.zhihu.com/p/{tid}"
        return title, truncate_text(excerpt, 300), url, images

    if ttype == "question":
        title = strip_html_to_text(str(target.get("title") or ""))
        excerpt = strip_html_to_text(str(target.get("excerpt") or target.get("detail") or ""))
        url = f"https://www.zhihu.com/question/{tid}"
        return title, truncate_text(excerpt, 240), url, images

    if ttype == "zvideo":
        title = strip_html_to_text(str(target.get("title") or ""))
        excerpt = strip_html_to_text(str(target.get("description") or target.get("excerpt") or ""))
        cover = str(target.get("image_url") or target.get("thumbnail") or "").strip()
        if _is_valid_content_image(cover):
            images.append(cover)
        url = f"https://www.zhihu.com/zvideo/{tid}"
        return title, truncate_text(excerpt, 260), url, images

    # Generic fallback (collection, column, topic, etc.)
    title = strip_html_to_text(str(target.get("title") or target.get("name") or ""))
    excerpt = strip_html_to_text(str(target.get("excerpt") or target.get("description") or ""))
    raw_url = str(target.get("url") or "")
    if raw_url.startswith("https://api.zhihu.com/"):
        url = "https://www.zhihu.com/" + raw_url.removeprefix("https://api.zhihu.com/").replace(
            "collections/", "collection/"
        )
    elif raw_url.startswith("http"):
        url = raw_url
    else:
        url = "https://www.zhihu.com"
    return title, truncate_text(excerpt, 240), url, images


def parse_activity_item(
    raw: dict[str, Any],
    *,
    subscribed_member_id: str,
    subscribed_name: str = "",
) -> FeedEvent | None:
    """Parses a single feed item from GET /people/{id}/activities into a normalized FeedEvent."""
    if not isinstance(raw, dict):
        return None
    target = raw.get("target")
    if not isinstance(target, dict) or not target:
        return None

    event_id = str(raw.get("id") or "")
    verb = str(raw.get("verb") or "")
    action_text = str(raw.get("action_text") or "").strip()
    if not action_text:
        action_text = ACTION_TEXT_BY_VERB.get(verb, "更新了动态")

    target_type = str(target.get("type") or "unknown")
    target_id = str(target.get("id") or "")
    if not event_id and not target_id:
        return None

    target_key = f"{target_type}:{target_id}" if target_id else f"event:{event_id}"
    category = classify_activity(verb, action_text)

    target_author = target.get("author")
    target_author_id = str(target_author.get("id") or "") if isinstance(target_author, dict) else ""
    is_self_interaction = (
        category == EventCategory.INTERACTION
        and bool(target_author_id)
        and target_author_id == subscribed_member_id
    )

    created_time = _safe_int(
        raw.get("created_time") or target.get("created_time") or target.get("created") or 0
    )
    is_sticky = bool(raw.get("is_sticky") or target.get("is_sticky"))

    actor = raw.get("actor")
    actor_name = str(actor.get("name") or "") if isinstance(actor, dict) else ""
    author_name = subscribed_name or actor_name or "知乎用户"

    title, excerpt, url, images = _extract_target_content(target)

    return FeedEvent(
        event_id=event_id or target_key,
        member_id=subscribed_member_id,
        author_name=author_name,
        verb=verb,
        action_text=action_text,
        category=category,
        target_type=target_type,
        target_id=target_id,
        target_key=target_key,
        target_author_id=target_author_id,
        is_self_interaction=is_self_interaction,
        is_sticky=is_sticky,
        created_time=created_time,
        title=title,
        excerpt=excerpt,
        url=url,
        images=images,
    )


def should_deliver_event(
    event: FeedEvent,
    *,
    mode: SubscriptionMode,
    watermark_ts: int,
    seen_target_keys: set[str],
) -> bool:
    """Applies target deduplication, sticky-old-post filtering, self-interaction suppression, and mode filtering."""
    if event.target_key in seen_target_keys:
        return False
    if event.is_sticky and watermark_ts > 0 and event.created_time <= watermark_ts:
        return False
    if watermark_ts > 0 and event.created_time > 0 and event.created_time < (watermark_ts - 60):
        return False
    if event.is_self_interaction:
        return False
    return mode != SubscriptionMode.ORIGIN or event.category == EventCategory.ORIGIN
