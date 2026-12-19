
"""Supabase storage for user videos and the shared music library."""

from pathlib import Path

VIDEO_BUCKET = "user_videos"
MUSIC_BUCKET = "music_library"


def _names(sb, user_id: str) -> list[str]:
    items = sb.storage.from_(VIDEO_BUCKET).list(
        user_id, {"limit": 1000}
    ) or []

    return sorted(
        (
            item["name"]
            for item in items
            if item.get("name", "").lower().endswith(".mp4")
        ),
        reverse=True,
    )


def save_video(sb, user_id: str, local_path: str, keep: int = 50) -> str:
    path = Path(local_path)
    remote = f"{user_id}/{path.name}"

    sb.storage.from_(VIDEO_BUCKET).upload(
        path=remote,
        file=path.read_bytes(),
        file_options={
            "content-type": "video/mp4",
            "upsert": "true",
        },
    )

    old = _names(sb, user_id)[keep:]
    if old:
        sb.storage.from_(VIDEO_BUCKET).remove(
            [f"{user_id}/{name}" for name in old]
        )

    return remote


def latest_videos(sb, user_id: str, dest_dir: Path, n: int = 50) -> list[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    output = []

    for name in _names(sb, user_id)[:n]:
        data = sb.storage.from_(VIDEO_BUCKET).download(
            f"{user_id}/{name}"
        )
        path = dest_dir / name
        path.write_bytes(data)
        output.append(path)

    return output


def ensure_music_library(sb, local_music_dir: Path) -> list[str]:
    """Use Supabase music first; upload local MP3s if the library is empty."""

    storage = sb.storage.from_(MUSIC_BUCKET)

    items = storage.list("", {"limit": 1000}) or []
    tracks = sorted(
        item["name"]
        for item in items
        if item.get("name", "").lower().endswith(".mp3")
    )

    if tracks:
        print(f"Supabase music library: {len(tracks)} tracks")
        return tracks

    local_music_dir = Path(local_music_dir)
    local_tracks = sorted(local_music_dir.glob("*.mp3"))

    if not local_tracks:
        raise RuntimeError(
            f"No MP3 files found in Supabase or {local_music_dir}"
        )

    print(f"Uploading {len(local_tracks)} local music tracks to Supabase")

    for track in local_tracks:
        storage.upload(
            path=track.name,
            file=track.read_bytes(),
            file_options={
                "content-type": "audio/mpeg",
                "upsert": "true",
            },
        )

    return [track.name for track in local_tracks]


def download_music_track(
    sb,
    track_name: str,
    destination_dir: Path,
) -> Path:
    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)

    destination = destination_dir / track_name


    data = sb.storage.from_(MUSIC_BUCKET).download(track_name)
    destination.write_bytes(data)

    return destination


def get_user_music_index(sb, user_id: str) -> int:
    result = (
        sb.table("user_configs")
        .select("music_index")
        .eq("user_id", user_id)
        .single()
        .execute()
    )

    return int((result.data or {}).get("music_index", 0))


def advance_user_music_index(
    sb,
    user_id: str,
    track_count: int,
    expected_index: int,
) -> int:
    result = sb.rpc(
        "advance_user_music_rotation",
        {
            "p_user_id": user_id,
            "p_track_count": track_count,
            "p_expected_index": expected_index,
        },
    ).execute()

    return int(result.data)
