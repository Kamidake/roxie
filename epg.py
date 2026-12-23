"""Generate XMLTV EPG data from decorated IPTV entries and catalog metadata."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
from collections.abc import Iterable, Mapping
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from metadata import event_key, extract_referrer, is_blocked_referrer

DEFAULT_DURATION_SECONDS = 4 * 3600

# XMLTV timestamps are formatted in Manila time.
# Do not shift timestamps by another 8 hours by default.
DEFAULT_EPG_SHIFT_HOURS = 0.0

MAX_ENDED_EPG_SECONDS = 60 * 60
XML_INVALID_CHARS_RE = re.compile(
    r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]'
)
SLUG_RE = re.compile(r'[^a-z0-9]+')

try:
    PHT = ZoneInfo('Asia/Manila')
except Exception:
    PHT = dt.timezone(dt.timedelta(hours=8))

EPG_URL = os.getenv(
    'EPG_URL',
    'https://raw.githubusercontent.com/'
    + os.getenv('GITHUB_REPOSITORY', 'Kamidake/Project101')
    + '/main/epg.xml',
)


def _env_shift_seconds() -> int:
    raw = os.getenv('EPG_SHIFT_HOURS')

    if raw is None or not raw.strip():
        return int(DEFAULT_EPG_SHIFT_HOURS * 3600)

    try:
        hours = float(raw.strip())
    except (TypeError, ValueError):
        return int(DEFAULT_EPG_SHIFT_HOURS * 3600)

    if not math.isfinite(hours):
        return int(DEFAULT_EPG_SHIFT_HOURS * 3600)

    return int(hours * 3600)


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _parse_utc_epoch(value: object) -> int:
    if isinstance(value, bool):
        return 0

    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return 0
        return int(value)

    if isinstance(value, dt.datetime):
        stamp = value
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        return int(stamp.astimezone(dt.timezone.utc).timestamp())

    if isinstance(value, str):
        raw = value.strip()

        if not raw:
            return 0

        try:
            num = float(raw)
            return int(num) if math.isfinite(num) else 0
        except ValueError:
            pass

        try:
            parsed = dt.datetime.fromisoformat(
                raw.replace('Z', '+00:00')
            )
        except ValueError:
            return 0

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)

        return int(
            parsed.astimezone(dt.timezone.utc).timestamp()
        )

    return 0


def _xmltv_ts(epoch_seconds: int) -> str:
    stamp = dt.datetime.fromtimestamp(
        int(epoch_seconds), tz=PHT
    )
    return stamp.strftime('%Y%m%d%H%M%S %z')


def _format_pht_start(start_epoch: int) -> str:
    return dt.datetime.fromtimestamp(
        int(start_epoch), tz=PHT
    ).strftime('%b %d @ %I:%M %p PHT')


def _xml_escape(value: object) -> str:
    cleaned = XML_INVALID_CHARS_RE.sub(
        '', str(value or '')
    )
    return escape(cleaned, {'"': '&quot;', "'": '&apos;'})


def _fallback_tvg_id(
    entry: Mapping[str, object]
) -> str:
    seed = ' | '.join(
        part
        for part in (
            str(
                entry.get('name')
                or entry.get('display_name')
                or ''
            ).strip(),
            str(entry.get('group') or '').strip(),
            str(entry.get('url') or '').strip(),
        )
        if part
    )

    slug = (
        SLUG_RE.sub('.', seed.lower()).strip('.')[:40]
        or 'stream'
    )

    digest = hashlib.sha1(
        seed.encode('utf-8')
    ).hexdigest()[:8]

    return f'{slug}.{digest}'


def resolve_tvg_id(
    entry: Mapping[str, object]
) -> str:
    """Return an explicit or deterministic TVG ID."""
    explicit = str(entry.get('tvg_id') or '').strip()

    if explicit:
        return explicit

    return _fallback_tvg_id(entry)


def _normalize_catalog(
    catalog: object
) -> list[Mapping[str, object]]:
    if isinstance(catalog, Mapping):
        for key in ('events', 'items', 'streams', 'catalog'):
            value = catalog.get(key)

            if isinstance(value, list):
                return [
                    item for item in value
                    if isinstance(item, Mapping)
                ]

        return []

    if isinstance(catalog, Iterable) and not isinstance(
        catalog, (str, bytes)
    ):
        return [
            item for item in catalog
            if isinstance(item, Mapping)
        ]

    return []


def _catalog_index(
    catalog: Iterable[Mapping[str, object]] | None
) -> dict[str, Mapping[str, object]]:
    index = {}

    for item in _normalize_catalog(catalog):
        for field in ('name', 'display_name', 'title'):
            label = str(item.get(field) or '').strip()

            if label:
                key = event_key(label)

                if key:
                    index.setdefault(key, item)

        url = str(item.get('url') or '').strip()

        if url:
            index.setdefault(url, item)

    return index


def _match_catalog(
    entry: Mapping[str, object],
    cat_by_key: Mapping[str, Mapping[str, object]],
) -> Mapping[str, object] | None:
    for field in ('name', 'display_name'):
        raw = str(entry.get(field) or '').strip()

        if raw:
            key = event_key(raw)

            if key and key in cat_by_key:
                return cat_by_key[key]

    url = str(entry.get('url') or '').strip()

    if url:
        return cat_by_key.get(url)

    return None


def resolve_epg_end_epoch(
    entry: Mapping[str, object],
    catalog_match: Mapping[str, object] | None = None,
) -> int:
    """Return the best available UTC end timestamp."""
    candidates = (
        entry.get('end_utc'),
        entry.get('ends_at'),
        catalog_match.get('end_utc') if catalog_match else None,
        catalog_match.get('ends_at') if catalog_match else None,
    )

    for candidate in candidates:
        epoch = _parse_utc_epoch(candidate)

        if epoch > 0:
            return epoch

    return 0


def is_epg_expired(
    entry: Mapping[str, object],
    catalog_match: Mapping[str, object] | None = None,
    *,
    now: int | None = None,
    max_age_seconds: int = MAX_ENDED_EPG_SECONDS,
) -> bool:
    """Check whether an event has expired beyond its grace period."""
    end_epoch = resolve_epg_end_epoch(entry, catalog_match)

    if end_epoch <= 0:
        return False

    now_ts = (
        int(dt.datetime.now(dt.timezone.utc).timestamp())
        if now is None else int(now)
    )

    return now_ts - end_epoch > max(0, int(max_age_seconds))


def filter_expired_epg_entries(
    entries: Iterable[Mapping[str, object]],
    catalog: Iterable[Mapping[str, object]] | None = None,
    *,
    now: int | None = None,
    max_age_seconds: int = MAX_ENDED_EPG_SECONDS,
) -> list[Mapping[str, object]]:
    """Remove expired entries."""
    now_ts = (
        int(dt.datetime.now(dt.timezone.utc).timestamp())
        if now is None else int(now)
    )

    cat_by_key = _catalog_index(catalog)
    kept = []

    for entry in entries:
        if not isinstance(entry, Mapping):
            continue

        cat_match = _match_catalog(entry, cat_by_key)

        if not is_epg_expired(
            entry,
            cat_match,
            now=now_ts,
            max_age_seconds=max_age_seconds,
        ):
            kept.append(entry)

    return kept


def _entry_title(
    entry: Mapping[str, object],
    catalog_match: Mapping[str, object] | None,
) -> str:
    for field in ('display_name', 'name', 'title'):
        value = str(entry.get(field) or '').strip()

        if value:
            return value

    if catalog_match:
        for field in ('display_name', 'name', 'title'):
            value = str(
                catalog_match.get(field) or ''
            ).strip()

            if value:
                return value

    return resolve_tvg_id(entry)


def _entry_category(
    entry: Mapping[str, object],
    catalog_match: Mapping[str, object] | None,
) -> str:
    for field in ('group', 'category', 'league'):
        value = str(entry.get(field) or '').strip()

        if value:
            return value

    if catalog_match:
        for field in ('group', 'category', 'league'):
            value = str(
                catalog_match.get(field) or ''
            ).strip()

            if value:
                return value

    return 'Live Events'


def _entry_icon(
    entry: Mapping[str, object],
    catalog_match: Mapping[str, object] | None,
) -> str:
    for field in ('poster', 'logo', 'icon'):
        value = str(entry.get(field) or '').strip()

        if value:
            return value

    if catalog_match:
        for field in ('poster', 'logo', 'icon'):
            value = str(
                catalog_match.get(field) or ''
            ).strip()

            if value:
                return value

    return ''


def build_xmltv(
    entries: Iterable[Mapping[str, object]],
    catalog: Iterable[Mapping[str, object]] | None = None,
    *,
    now: int | None = None,
    default_duration_seconds: int = DEFAULT_DURATION_SECONDS,
    shift_seconds: int | None = None,
    generator_name: str = 'Project101',
) -> str:
    """Build an XMLTV document matching playlist TVG IDs."""

    now_ts = (
        int(dt.datetime.now(dt.timezone.utc).timestamp())
        if now is None else int(now)
    )

    offset_sec = (
        _env_shift_seconds()
        if shift_seconds is None
        else _safe_int(shift_seconds)
    )

    cat_by_key = _catalog_index(catalog)

    duration_sec = max(
        60,
        _safe_int(
            default_duration_seconds,
            DEFAULT_DURATION_SECONDS,
        ),
    )

    channels: dict[str, tuple[str, str]] = {}
    programmes = []

    for entry in entries:
        if not isinstance(entry, Mapping):
            continue

        referrer = str(
            entry.get('page') or extract_referrer(entry) or ''
        ).strip()

        if is_blocked_referrer(
            referrer, extract_referrer(entry)
        ):
            continue

        cat_match = _match_catalog(entry, cat_by_key)

        if is_epg_expired(
            entry, cat_match, now=now_ts
        ):
            continue

        channel_id = resolve_tvg_id(entry)
        title = _entry_title(entry, cat_match)
        category = _entry_category(entry, cat_match)
        icon = _entry_icon(entry, cat_match)

        channels.setdefault(
            channel_id, (title, icon)
        )

        start_epoch = (
            _parse_utc_epoch(entry.get('start_utc'))
            or _parse_utc_epoch(entry.get('starts_at'))
            or (
                _parse_utc_epoch(
                    cat_match.get('starts_at')
                ) if cat_match else 0
            )
            or (
                _parse_utc_epoch(
                    cat_match.get('start_utc')
                ) if cat_match else 0
            )
            or now_ts
        )

        end_epoch = resolve_epg_end_epoch(
            entry, cat_match
        )

        if end_epoch <= start_epoch:
            end_epoch = start_epoch + duration_sec

        # Apply the same offset to both timestamps.
        start_attr = _xmltv_ts(
            start_epoch + offset_sec
        )

        stop_attr = _xmltv_ts(
            end_epoch + offset_sec
        )

        desc_parts = [title]

        if entry.get('start_utc') or entry.get('starts_at'):
            desc_parts.append(
                f'Scheduled: {_format_pht_start(start_epoch)}'
            )

        if entry.get('provider'):
            desc_parts.append(
                f'Source: {entry["provider"]}'
            )

        desc = ' | '.join(desc_parts)

        prog_lines = [
            f'  <programme start="{_xml_escape(start_attr)}" '
            f'stop="{_xml_escape(stop_attr)}" '
            f'channel="{_xml_escape(channel_id)}">',
            f'    <title lang="en">{_xml_escape(title)}</title>',
            f'    <desc lang="en">{_xml_escape(desc)}</desc>',
            f'    <category lang="en">{_xml_escape(category)}</category>',
        ]

        if icon:
            prog_lines.append(
                f'    <icon src="{_xml_escape(icon)}" />'
            )

        prog_lines.append('  </programme>')
        programmes.append('\n'.join(prog_lines))

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<tv generator-info-name="{_xml_escape(generator_name)}">',
    ]

    for channel_id, (title, icon) in channels.items():
        lines.append(
            f'  <channel id="{_xml_escape(channel_id)}">'
        )

        lines.append(
            f'    <display-name>{_xml_escape(title)}</display-name>'
        )

        if icon:
            lines.append(
                f'    <icon src="{_xml_escape(icon)}" />'
            )

        lines.append('  </channel>')

    lines.extend(programmes)
    lines.append('</tv>')

    return '\n'.join(lines) + '\n'


def write_xmltv(
    path: str | os.PathLike[str],
    entries: Iterable[Mapping[str, object]],
    catalog: Iterable[Mapping[str, object]] | None = None,
    **kwargs: object,
) -> str:
    """Write XMLTV atomically and return its contents."""

    xml_content = build_xmltv(
        entries,
        catalog=catalog,
        **kwargs,
    )

    target = Path(path)
    target.parent.mkdir(
        parents=True, exist_ok=True
    )

    temporary = target.with_name(
        target.name + '.tmp'
    )

    try:
        temporary.write_text(
            xml_content,
            encoding='utf-8',
        )
        temporary.replace(target)
    finally:
        if temporary.exists():
            temporary.unlink()

    return xml_content


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Build XMLTV EPG from entries JSON.'
    )

    parser.add_argument(
        '--entries',
        required=True,
        help='Path to JSON file containing entries.',
    )

    parser.add_argument(
        '--catalog',
        help='Optional path to catalog JSON.',
    )

    parser.add_argument(
        '--output',
        default='epg.xml',
        help='Output XMLTV path.',
    )

    args = parser.parse_args(argv)

    entries_data = json.loads(
        Path(args.entries).read_text(
            encoding='utf-8'
        )
    )

    if not isinstance(entries_data, list):
        parser.error('--entries must contain a JSON array.')

    catalog_data = None

    if args.catalog:
        catalog_data = json.loads(
            Path(args.catalog).read_text(
                encoding='utf-8'
            )
        )

    write_xmltv(
        args.output,
        entries_data,
        catalog=catalog_data,
    )

    print(f'XMLTV generated: {args.output}')

    return 0


if __name__ == '__main__':
    sys.exit(_cli())
