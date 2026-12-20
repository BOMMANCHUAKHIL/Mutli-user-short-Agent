"""The brain: topic -> content -> verified images -> poster(s) -> video -> upload."""
import json
import random
import time
from pathlib import Path
import hashlib
import requests
from .facebook_uploader import upload_reel
from .food_fetcher import ImageFetcher, to_data_uri
from .groq_pool import GroqPool
from .html_renderer import render_many
from .poster_composer import render_html,CUSTOM_STARTER
from .reviewer_agent import find_mismatches
from .telugu_generator import ContentGenerator, TABLE_ROWS_NEEDED
from .video_composer import compose_video, _next_music
from .video_store import (
    save_video,
    ensure_music_library,
    download_music_track,
    get_user_music_index,
    advance_user_music_index,
)
from .youtube_uploader import upload_short, YouTubeRestrictedError
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "output"


def load_config() -> dict:
    defaults = {"duration": 10, "fps": 24, "privacy": "public",
                "allow_ai_fallback": True, "question_seconds": 10}
    try:
        defaults.update(json.loads((ROOT / "config.json").read_text()))
    except Exception:
        pass
    return defaults

def download_branding_image(url: str | None, name: str) -> str | None:
    if not url:
        return None

    # Already a local image path
    local_path = Path(url)

    if local_path.is_file():
        return str(local_path)

    if not url.startswith(("https://", "http://")):
        return None

    branding_dir = OUT / "branding"
    branding_dir.mkdir(parents=True, exist_ok=True)

    file_hash = hashlib.sha256(
        url.encode("utf-8")
    ).hexdigest()[:12]

    extension = ".png"

    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type", ""
        ).lower()

        if "jpeg" in content_type or "jpg" in content_type:
            extension = ".jpg"
        elif "webp" in content_type:
            extension = ".webp"

        output_path = (
            branding_dir / f"{name}_{file_hash}{extension}"
        )

        output_path.write_bytes(response.content)

        return str(output_path)

    except Exception as exc:
        raise RuntimeError(
            f"Could not download {name} branding image: {exc}"
        ) from exc
class ShortsOrchestrator:
    def __init__(
            self,
            groq_key: str,
            pixabay_keys: str,
            topic: str,
            subtopic: str = "",
            language: str = "English",
            mode: str = "table",
            system_prompt: str | None = None,
            html_template: str | None = None,
            custom_python: str | None = None,
            pexels_key: str | None = None,
            youtube_token: str | None = None,
            facebook_page_id: str | None = None,
            facebook_token: str | None = None,
            watermark: str = "",
            config: dict | None = None,

            # ── NEW BRANDING PARAMS ──
            enable_youtube: bool = True,
            enable_facebook: bool = True,
            youtube_profile_pic: str | None = None,
            facebook_profile_pic: str | None = None,
            youtube_watermark: str | None = None,
            facebook_watermark: str | None = None,
            subscribe_gif: str | None = None,
            custom_num_images: int = 0,
            requires_images: bool = True,
            supabase_client=None,
            user_id: str | None = None,


    ):
        self.cfg = config or load_config()
        self.topic, self.sub = topic, subtopic
        self.language = language or "English"
        self.mode = mode if mode in ("table", "story", "puzzle", "mixed", "custom") else "table"

        self.html_template = html_template
        self.custom_python = custom_python
        self.watermark = watermark or ""
        self.custom_num_images = custom_num_images
        self.requires_images = requires_images
        # Upload Targets
        self.yt_token = youtube_token if enable_youtube else None
        self.fb_page = facebook_page_id if enable_facebook else None
        self.fb_token = facebook_token if enable_facebook else None

        # Branding
        self.youtube_profile_pic = youtube_profile_pic
        self.facebook_profile_pic = facebook_profile_pic
        self.youtube_watermark = youtube_watermark
        self.facebook_watermark = facebook_watermark
        self.subscribe_gif = subscribe_gif or str(ROOT / "assets" / "branding" / "subscribe.gif")

        self.pool = GroqPool(groq_key)
        self.gen = ContentGenerator(self.pool, self.language, system_prompt)
        self.fetcher = ImageFetcher(
            self.pool, pixabay_keys, pexels_key, OUT / "food_cache",
            self.cfg.get("allow_ai_fallback", True)
        )
        self.sources: list[str] = []

        # Supabase user storage and music rotation
        self.supabase_client = supabase_client
        self.user_id = user_id

    # ── per-mode builders: return (list of html strings, content) ──────
    def _fetch(self, pairs):
        res = self.fetcher.fetch_many(pairs)
        self.sources += [r["source"] for r in res if r]
        return res

    def _build_table(self, c: dict):
        rows = c["rows"]

        # IF NO IMAGES ARE REQUIRED, SKIP EVERYTHING AND RETURN TEXT-ONLY ROWS
        if not self.requires_images:
            chosen = []
            for i, r in enumerate(rows[:TABLE_ROWS_NEEDED]):
                chosen.append({
                    "tag": r["tag"],
                    "a_label": r["a"]["label"],
                    "a_img": "",  # Empty string instead of an image
                    "b_label": r["b"]["label"],
                    "b_img": "",  # Empty string instead of an image
                })
            ctx = {
                "title": c["title"],
                "col_a_title": c["col_a_title"],
                "col_b_title": c["col_b_title"],
                "rows": chosen,
                "tips": c["tips"],
                "watermark": self.watermark
            }
            return [render_html("table", ctx, self.html_template, self.custom_python)]

        # --- NORMAL IMAGE LOGIC CONTINUES BELOW ---
        items = [x for r in rows for x in (r["a"], r["b"])]
        bad = find_mismatches(self.pool, self.language, items)
        valid_rows = [ (i, r) for i, r in enumerate(rows) if 2 * i not in bad and 2 * i + 1 not in bad ]

        chosen = []

        def fetch_verified(item):
            query = item.get("query", "")
            alt = item.get("alt", "")
            label = item.get("label", "")
            candidates = [(query, alt), (alt, query), (label, alt), (label, query)]
            seen = set()

            for search_query, alternative in candidates:
                if not search_query: continue
                pair = (search_query, alternative)
                if pair in seen: continue
                seen.add(pair)
                try:
                    result = self._fetch([pair])[0]
                    if result: return result
                except Exception as exc:
                    pass
            return None

        print(f"Table image verification: {len(valid_rows)} valid rows out of {len(rows)}")

        for index, row in valid_rows:
            if len(chosen) >= TABLE_ROWS_NEEDED:
                break
            print(f"Processing table row {index + 1}: {row['tag']}")
            image_a = fetch_verified(row["a"])
            image_b = fetch_verified(row["b"])
            if not image_a or not image_b:
                print(f"Skipping row {index + 1}: could not verify both images")
                continue
            chosen.append({
                "tag": row["tag"],
                "a_label": row["a"]["label"],
                "a_img": to_data_uri(image_a["bytes"]),
                "b_label": row["b"]["label"],
                "b_img": to_data_uri(image_b["bytes"]),
            })
            print(f"Verified row {len(chosen)}/{TABLE_ROWS_NEEDED}")

        # 2. LOWER THE MINIMUM REQUIREMENT FROM 7 TO 4
        if len(chosen) < 4:
            raise RuntimeError(f"only {len(chosen)} rows have verified images (need at least 4)")

        ctx = {"title": c["title"], "col_a_title": c["col_a_title"], "col_b_title": c["col_b_title"],
               "rows": chosen, "tips": c["tips"], "watermark": self.watermark}
        return [render_html("table", ctx, self.html_template, self.custom_python)]

    def _build_story(self, c: dict):
        res = self._fetch([(c["image"]["query"], c["image"]["alt"])])[0]
        if not res:
            raise RuntimeError("no verified image for the story")
        ctx = {"title": c["title"], "story": c["story"], "image": to_data_uri(res["bytes"]),
               "image_label": c["image"]["label"], "hashtags": c["hashtags"], "watermark": self.watermark}
        return [render_html("story", ctx,custom_python=self.custom_python)]

    def _build_puzzle(self, c: dict):
        res = self._fetch([(o["query"], o["alt"]) for o in c["options"]])
        if not all(res):
            raise RuntimeError("a puzzle option has no verified image")
        opts = [{"label": o["label"], "img": to_data_uri(r["bytes"])} for o, r in zip(c["options"], res)]
        base = {"title": c["title"], "question": c["question"], "options": opts,
                "answer_index": c["answer_index"], "explanation": c["explanation"],
                "hint": "⏳ A · B · C · D ?", "watermark": self.watermark}
        return [
            render_html("puzzle", {**base, "reveal": False}, custom_python=self.custom_python),
            render_html("puzzle", {**base, "reveal": True}, custom_python=self.custom_python),
        ]

    @staticmethod
    def _label_items(c: dict) -> list[dict]:
        if c["mode"] == "story":
            return [c["image"]]
        if c["mode"] == "puzzle":
            return c["options"]
        if c["mode"] == "custom":
            return c.get("images", [])
        return []

    def _build_custom(self, c: dict):
        from .custom_python import apply_custom_python
        import math

        context = dict(c) if isinstance(c, dict) else {}

        context.setdefault("title", "")
        context.setdefault("text", "")
        context.setdefault("caption", "")
        context.setdefault("hashtags", [])
        context.setdefault("watermark", self.watermark)
        context.setdefault("images", [])
        context.setdefault("labels", [])
        context["is_custom"] = True

        # Execute custom Python exactly once.
        context = apply_custom_python(context, self.custom_python)

        scenes = context.get("scenes")

        # Single-poster mode is also processed through image preparation.
        if not scenes:
            scenes = [{
                "title": context.get("title", ""),
                "text": context.get("text", ""),
                "images": context.get("images", []),
                "labels": context.get("labels", []),
            }]

            single_poster = True
        else:
            single_poster = False

        if not isinstance(scenes, list) or len(scenes) > 20:
            raise ValueError(
                "Scenes must be a list containing 1 to 20 scenes."
            )

        htmls = []
        durations = []

        for index, scene in enumerate(scenes):

            if not isinstance(scene, dict):
                raise ValueError(
                    f"Scene {index + 1} must be a dictionary."
                )

            scene_context = dict(context)
            scene_context.pop("scenes", None)
            scene_context.update(scene)

            # Validate and fetch this scene's own images.
            raw_images = scene_context.get("images") or []

            if not isinstance(raw_images, list):
                raise ValueError(
                    f"Scene {index + 1}: images must be a list."
                )

            image_items = []

            for item in raw_images:
                if not isinstance(item, dict):
                    raise ValueError(
                        f"Scene {index + 1}: invalid image item."
                    )

                label = str(item.get("label") or "").strip()
                query = str(item.get("query") or "").strip()
                alt = str(item.get("alt") or "").strip()

                if not label or not query:
                    raise ValueError(
                        f"Scene {index + 1}: image needs label and query."
                    )

                image_items.append({
                    "label": label,
                    "query": query,
                    "alt": alt,
                })

            if image_items:
                bad = find_mismatches(
                    self.pool,
                    self.language,
                    image_items
                )

                if bad:
                    raise RuntimeError(
                        f"Scene {index + 1}: image verification failed."
                    )

                results = self._fetch([
                    (item["query"], item["alt"])
                    for item in image_items
                ])

                if len(results) != len(image_items) or not all(results):
                    raise RuntimeError(
                        f"Scene {index + 1}: could not fetch all images."
                    )

                scene_context["images"] = [
                    to_data_uri(result["bytes"])
                    for result in results
                ]

                scene_context["labels"] = [
                    item["label"]
                    for item in image_items
                ]

            else:
                scene_context["images"] = []

            # Multi-scene durations.
            if not single_poster:
                scene_duration = scene.get("duration", 0)

                if isinstance(scene_duration, bool):
                    raise ValueError(
                        f"Scene {index + 1} has an invalid duration."
                    )

                try:
                    scene_duration = float(scene_duration)
                except (TypeError, ValueError):
                    raise ValueError(
                        f"Scene {index + 1} has an invalid duration."
                    )

                if not math.isfinite(scene_duration) or scene_duration <= 0:
                    raise ValueError(
                        f"Scene {index + 1} duration must be positive."
                    )

                durations.append(scene_duration)

            scene_context.pop("duration", None)

            htmls.append(
                render_html(
                    "custom",
                    scene_context,
                    self.html_template,
                    None
                )
            )

        self._last_custom_scene_durations = (
            None if single_poster else durations
        )

        return htmls

        self._last_custom_scene_durations = durations

        return htmls

    # ── main entry ─────────────────────────────────────────────────────
    def run_cycle(self) -> dict:
        mode = (random.choice(["table", "story", "puzzle"])
                if self.mode == "mixed" else self.mode)

        content = None
        for attempt in range(3):
            content = self.gen.generate(
                mode, self.topic, self.sub,
                num_images=self.custom_num_images,
            )
            items = self._label_items(content)
            if items and find_mismatches(self.pool, self.language, items):
                content = None
                continue
            break
        if content is None:
            raise RuntimeError("content kept failing the label check")

        builder = {
            "table": self._build_table,
            "story": self._build_story,
            "puzzle": self._build_puzzle,
            "custom": self._build_custom,
        }[mode]

        htmls = builder(content)

        scene_durations = None

        if mode == "custom":
            scene_durations = getattr(
                self,
                "_last_custom_scene_durations",
                None
            )

        stamp = time.strftime("%Y%m%d-%H%M%S")

        posters = render_many([
            (h, OUT / "posters" / f"{stamp}_{i}.png")
            for i, h in enumerate(htmls)
        ])

        raw_tags = content.get("hashtags", [])

        if isinstance(raw_tags, str):
            tags = raw_tags.split()
        elif isinstance(raw_tags, (list, tuple)):
            tags = [str(tag) for tag in raw_tags]
        else:
            tags = []

        if "#Shorts" not in tags:
            tags.append("#Shorts")

        caption = str(content.get("caption", "") or "")

        description = (
            f"{caption}\n\n{' '.join(tags)}"
        ).strip()

        result = {
            "mode": mode,
            "title": content.get(
                "yt_title",
                content.get("title", "New Short")
            ),
            "video": None,
            "youtube_video": None,
            "youtube_token_json": None,
            "facebook_video": None,
            "youtube_url": None,
            "facebook_video_id": None,
            "errors": [],
        }

        # Download platform-specific profile pictures
        youtube_profile_path = download_branding_image(
            self.youtube_profile_pic,
            "youtube_profile"
        )

        facebook_profile_path = download_branding_image(
            self.facebook_profile_pic,
            "facebook_profile"
        )

        print("YouTube profile image:", youtube_profile_path)
        print("Facebook profile image:", facebook_profile_path)

        if self.youtube_profile_pic and not youtube_profile_path:
            result["errors"].append("YouTube profile picture could not be loaded.")

        if self.facebook_profile_pic and not facebook_profile_path:
            result["errors"].append("Facebook profile picture could not be loaded.")

        # Select one music track for both platform videos.
        music_tracks = []
        music_index = None

        if self.supabase_client and self.user_id:
            music_tracks = ensure_music_library(
                self.supabase_client,
                ROOT / "assets" / "music",
            )

            if music_tracks:
                music_index = get_user_music_index(
                    self.supabase_client,
                    self.user_id,
                ) % len(music_tracks)

                shared_music = download_music_track(
                    self.supabase_client,
                    music_tracks[music_index],
                    OUT / "music_cache",
                )
            else:
                music_index = None
                shared_music = _next_music()
        else:
            # Legacy local fallback
            shared_music = _next_music()

        # Common settings for YouTube and Facebook.
        common_video_settings = {
            "duration": 10,
            "fps": int(self.cfg.get("fps", 30)),
            "countdown_first": mode == "puzzle",
            "question_seconds": 7,
            "puzzle_mode": mode == "puzzle",
            "music_path": shared_music,
            "include_audio": True,
            "scene_durations": scene_durations,
        }

        # ------------------------------------
        # YOUTUBE VIDEO
        # ------------------------------------
        if self.yt_token:
            try:
                youtube_video = compose_video(
                    posters,
                    OUT / "videos" / f"{stamp}_youtube.mp4",
                    profile_pic_path=youtube_profile_path,
                    # THIS IS THE FIX: Use watermark instead of "YouTube"
                    branding_title=self.youtube_watermark or "",
                    subscribe_gif_path=self.subscribe_gif,
                    watermark_text="",  # Empty to avoid duplicate at top right
                    **common_video_settings,
                )

                result["youtube_video"] = str(youtube_video)
                result["video"] = str(youtube_video)

                youtube_url, updated_youtube_token = upload_short(
                    self.yt_token,
                    str(youtube_video),
                    result["title"],
                    description,
                    tags,
                    self.cfg["privacy"],
                    return_token=True,
                )

                result["youtube_url"] = youtube_url
                result["youtube_token_json"] = updated_youtube_token


            except YouTubeRestrictedError as exc:

                result["errors"].append(f"youtube_restricted: {str(exc)}")

                result["youtube_restricted"] = True  # <--- FLAG IT

            except Exception as exc:

                result["errors"].append(

                    f"youtube: {str(exc)[:300]}"

                )

        # ------------------------------------
        # FACEBOOK VIDEO
        # ------------------------------------
        if self.fb_page and self.fb_token:
            try:
                facebook_video = compose_video(
                    posters,
                    OUT / "videos" / f"{stamp}_facebook.mp4",
                    profile_pic_path=facebook_profile_path,
                    # THIS IS THE FIX: Use watermark instead of "Facebook"
                    branding_title=self.facebook_watermark or "",
                    subscribe_gif_path=None,
                    watermark_text="",  # Empty to avoid duplicate at top right
                    **common_video_settings,
                )

                result["facebook_video"] = str(facebook_video)

                result["facebook_video_id"] = upload_reel(
                    self.fb_page,
                    self.fb_token,
                    str(facebook_video),
                    description,
                    ai_generated="ai" in self.sources,
                )

            except Exception as exc:
                result["errors"].append(
                    f"facebook: {str(exc)[:300]}"
                )

        # If neither platform is configured, generate a plain preview
        if not self.yt_token and not (self.fb_page and self.fb_token):
            preview_video = compose_video(
                posters,
                OUT / "videos" / f"{stamp}_preview.mp4",
                **common_video_settings,
            )

            result["video"] = str(preview_video)

        uploads_wanted = (
                bool(self.yt_token)
                or bool(self.fb_page and self.fb_token)
        )

        if uploads_wanted and not (
                result["youtube_url"]
                or result["facebook_video_id"]
        ):
            raise RuntimeError(
                "All uploads failed: " + "; ".join(result["errors"])
            )

        # At least one platform upload succeeded.
        upload_succeeded = bool(
            result["youtube_url"]
            or result["facebook_video_id"]
        )

        if upload_succeeded and self.supabase_client and self.user_id:

            # Create a separate 45-second video without music.
            try:
                # Create a separate 10-second archive without music.
                archive_video = compose_video(
                    posters=posters,
                    out_path=OUT / "videos" / f"{stamp}_archive.mp4",
                    duration=10,
                    fps=int(self.cfg.get("fps", 30)),
                    countdown_first=(mode == "puzzle"),
                    question_seconds=7,
                    puzzle_mode=(mode == "puzzle"),
                    music_path=None,
                    include_audio=False,
                    scene_durations=scene_durations,
                )

                archive_remote_path = save_video(
                    self.supabase_client,
                    self.user_id,
                    str(archive_video),
                )

                result["archive_video"] = archive_remote_path

            except Exception as exc:
                # Archive failure must not undo a successful platform upload.
                result["errors"].append(
                    f"archive: {str(exc)[:300]}"
                )

            # Advance only after a successful YouTube or Facebook upload.
            if music_index is not None:
                try:
                    result["music_index"] = advance_user_music_index(
                        self.supabase_client,
                        self.user_id,
                        len(music_tracks),
                        music_index,
                    )
                except Exception as exc:
                    result["errors"].append(
                        f"music_rotation: {str(exc)[:300]}"
                    )

        return result
