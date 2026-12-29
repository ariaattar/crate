"""Line-delimited JSON events for the Swift client. One process per operation."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, replace
from pathlib import Path

from .soundcloud_config import CONFIG_DIR, load_config


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), default=str, allow_nan=False), flush=True)


def progress(message, current=0, total=0):
    emit("progress", message=message, current=current, total=total)


def previous_source(url):
    for path in (CONFIG_DIR / "sync").glob("*.json"):
        try:
            saved = json.loads(path.read_text())
            if saved.get("url", "").rstrip("/") == url.strip().rstrip("/"):
                return saved
        except (ValueError, OSError, AttributeError):
            continue
    return {}


def sources():
    from . import playlist_sorter as sorter
    from .rekordbox_sync import rekordbox_running
    config = load_config()
    previous = previous_source(config.likes_url)
    info = dict(likes_url=config.likes_url, output_dir=config.output_path,
                preferred_id=previous.get("rekordbox_playlist_id") or "",
                running=rekordbox_running())
    try:
        return dict(info, **sorter.library_snapshot())
    except Exception as exc:
        return dict(info, playlists=[], collection=[], order={}, warning=f"Could not load Rekordbox playlists. {exc}")


def resolve(payload):
    from .soundcloud_downloader import collect_download_plan, DownloadEntry, DownloadPlan, validate_soundcloud_url
    from .local_catalog import CatalogIndex, load_catalog

    url = payload["url"].strip()
    previous = previous_source(url)
    folder = Path(payload.get("folder") or previous.get("target_dir") or load_config().output_path).expanduser()
    progress("Reading SoundCloud…")
    validate_soundcloud_url(url)
    catalog = CatalogIndex(load_catalog(extra_folders=(folder,)))
    known = catalog.match(url=url)
    if known:
        plan = DownloadPlan([DownloadEntry(url=url, id=known["source_id"], title=known["title"],
                                           artist=known["artist"])])
    else:
        plan = collect_download_plan([url])
    if not plan.entries:
        raise ValueError("No tracks found. Check the link and its visibility.")
    entries = [dict(asdict(e), existing=bool(catalog.match(e.id, e.url))) for e in plan.entries]
    return dict(title=plan.title or plan.entries[0].label, folder=folder,
                playlist_name=previous.get("rekordbox_playlist") or plan.title or "SoundCloud",
                playlist_id=str(previous.get("rekordbox_playlist_id") or ""), entries=entries)


def prepare(payload):
    """Work from the exact reviewed order. Never resolve the playlist a second time."""
    from .audio_features import analyze_file, write_id3_tags
    from .rekordbox_sync import registered_audio, write_m3u, write_rekordbox_xml
    from .soundcloud_common import archive_for_output, safe_slug, features_to_dict
    from .soundcloud_downloader import (
        DownloadEntry, _download_destination, download_entries, import_local_replacement, validate_soundcloud_url,
    )
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from .artwork import cached_cover, embed_cover, prepare_cover
    from .local_catalog import CatalogIndex, load_catalog
    from .soundcloud_downloader import local_track_index
    from threading import Lock

    data = payload["plan"]
    folder = Path(data["folder"]).expanduser().resolve()
    reviewed = {}
    for e in data["entries"]:
        entry = DownloadEntry(url=validate_soundcloud_url(e["url"]), id=e.get("id"),
                              title=e.get("title"), artist=e.get("artist"), artwork_url=e.get("artwork_url"),
                              downloadable=e.get("downloadable"))
        reviewed.setdefault(entry.id or entry.url, entry)
    entries = list(reviewed.values())
    if not entries:
        raise ValueError("Choose at least one track to import.")
    config = load_config()
    cues = payload.get("hot_cues") is True
    done = 0
    lock = Lock()

    def status(message):
        nonlocal done
        with lock:
            if any(word in message for word in ("] saved ", "] failed ")):
                done += 1
            progress(message, done, 2 * len(entries))

    protected = set()
    if payload.get("replacement"):
        if len(entries) != 1:
            raise ValueError("Choose one replacement at a time.")
        e = entries[0]
        source = Path(payload["replacement"]).expanduser().resolve()
        title = e.label
        # Never replace the bytes of a managed file used by another playlist.
        counter = 0
        while True:
            target = _download_destination(folder, replace(e, title=title))
            if source == target or (not target.is_file() and not target.is_symlink()):
                break
            counter += 1
            title = f"Local {counter} - {e.label}"
        path = import_local_replacement(source, output_dir=folder, track_id=e.id, title=title)
        if path.resolve() == source:
            protected.add(path.resolve())
        files = [(e, path)]
        failures = []
    else:
        progress("Checking local files…")
        existing = local_track_index(folder)
        protected = {p.resolve() for paths in existing.values() for p in paths}
        known = CatalogIndex(load_catalog(extra_folders=(folder,)))
        protected.update(Path(t["path"]).resolve() for t in known.by_id.values())
        registered = {}
        if payload.get("reuse_registered") is True:
            from sqlalchemy.exc import SQLAlchemyError
            try:
                registered = registered_audio(
                    {e.id for e in entries if e.id}, playlist_id=data.get("playlist_id") or "",
                    playlist_name=data.get("playlist_name") or "",
                )
            except (ImportError, OSError, SQLAlchemyError):
                progress("Rekordbox unavailable. Checking the local library…")
            protected.update(p.resolve() for p in registered.values())
        files, failures, missing = [], [], []
        for entry in entries:
            try:
                path = registered.get(entry.id) or known.reuse(entry, folder)
                if path is None:
                    missing.append(entry)
                    continue
                files.append((entry, path))
                done += 1
                progress(f"Reused {entry.label}", done, 2 * len(entries))
            except (OSError, ValueError) as exc:
                failures.append(dict(entry=asdict(entry), message=str(exc)))
        if missing:
            results = download_entries(
                missing, output_dir=folder, workers=max(1, min(config.workers, 8)),
                quality=config.quality, fragments=max(1, min(config.fragments, 8)),
                archive=archive_for_output(folder, data["title"]), status=status,
            )
            files.extend((r.entry, r.output_paths[0]) for r in results if r.ok and r.output_paths)
            failures.extend(dict(entry=asdict(r.entry), message=r.error or "No playable audio was returned.")
                            for r in results if not r.ok or not r.output_paths)
        order = {(e.id, e.url): i for i, e in enumerate(entries)}
        files.sort(key=lambda pair: order.get((pair[0].id, pair[0].url), len(order)))
    prepared = [None] * len(files)

    # Cover requests run independently of the two CPU analysis workers.
    def cover(entry, path):
        return prepare_cover(path, entry.id or "", entry.artwork_url)

    def analyze(entry, path):
        features = analyze_file(path, output_dir=folder, generate_cues=cues)
        # Keep accurate embedded metadata when a flat playlist provides only an ID.
        features = replace(features, source_url=entry.url, source_id=entry.id or features.source_id,
                           title=entry.title if entry.title and entry.title != entry.id else features.title,
                           artist=entry.artist or features.artist,
                           cue_hints=[c for c in features.cue_hints if cues and c.hotcue_slot is not None])
        return features

    progress("Analyzing keys and beat grids…", len(entries), 2 * len(entries))
    with ThreadPoolExecutor(max_workers=2) as pool, ThreadPoolExecutor(max_workers=4) as artwork:
        covers = [artwork.submit(cover, *pair) for pair in files]
        pending = {pool.submit(analyze, *pair): i for i, pair in enumerate(files)}
        for n, future in enumerate(as_completed(pending), 1):
            i = pending[future]
            entry, path = files[i]
            try:
                item = future.result()
                author = covers[i].result()
                if author and not item.artist:
                    item = replace(item, artist=author)
                if path.resolve() not in protected:
                    cached = cached_cover(path, item.source_id)
                    if cached and cached.is_file() and not cached.is_symlink():
                        embed_cover(path, None, cached=cached)
                    write_id3_tags(path, item)
                prepared[i] = item
            except Exception as exc:
                failures.append(dict(entry=asdict(entry), message=f"Analysis failed. {exc}"))
            progress(f"Analyzed {n} of {len(files)} · {entry.label}", len(entries) + n, 2 * len(entries))
    items = [x for x in prepared if x]
    exported = ""
    if items:
        from datetime import datetime
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        export = folder / "Crate Exports" / f'{safe_slug(data["title"])}-{stamp}'
        write_m3u(items, export / "playlist.m3u8")
        write_rekordbox_xml(items, export / "rekordbox-import.xml")
        exported = str(export)
    rows = [features_to_dict(t) for t in items]
    if payload.get("replacement"):
        for row in rows:
            row["local_replacement"] = True
    return dict(features=rows, failures=failures, export_dir=exported)


def sync(payload):
    from .rekordbox_sync import push_tracks_to_playlist
    from .soundcloud_common import features_from_dict
    items, replacements = [], set()
    for raw in payload["features"]:
        fields = dict(raw)
        if fields.pop("local_replacement", False) is True:
            replacements.add(str(Path(fields["path"]).resolve()))
        items.append(features_from_dict(fields))
    name = payload["playlist_name"].strip()
    if not name:
        raise ValueError("Enter a playlist name.")
    target = payload.get("playlist_id") or None
    result = push_tracks_to_playlist(items, playlist_name=name, playlist_id=target,
                                     create_playlist=not target,
                                     replacement_paths=frozenset(replacements),
                                     cue_mode="fill" if payload.get("hot_cues") is True else "off")
    return asdict(result)


def dispatch(command, payload):
    if command == "sources":
        from .local_catalog import load_catalog
        return dict(sources(), catalog=load_catalog())
    if command == "resolve":
        return resolve(payload)
    if command == "prepare":
        return prepare(payload)
    if command == "sync":
        return sync(payload)
    from . import playlist_sorter as sorter
    if command == "tracks":
        return dict(tracks=sorter.playlist_tracks(payload["id"], include_memberships=True))
    if command == "apply":
        return sorter.apply_assignments(payload["assignments"])
    if command == "create":
        return sorter.create_playlist(payload["name"])
    raise ValueError("Unknown operation")


def main():
    try:
        payload = json.load(sys.stdin)
        result = dispatch(sys.argv[1], payload)
        emit("done", **result)
        return 0
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        if token := os.environ.get("SOUNDCLOUD_ACCESS_TOKEN"):
            message = message.replace(token, "…")
        emit("error", message=message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
