"""Character references, scene images (with AI vision QA: Gemini or Claude) and image-to-video clips.

Rule: when fal.ai is usable (FAL_KEY set and the account has credit) it makes the images (Nano Banana 3)
and the animation (Kling 4.0). Otherwise the best free route is used: images from Cloudflare Workers AI's
free tier (FLUX.2 klein, with character references) and a cinematic camera move instead of AI animation.
If fal runs out of credit part-way, finished work is kept and the rest switches to the free route."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image

from . import prompts
from .config import ASSETS, env
from .llm import LLM, LLMError, image_block
from .media import download, extract_frame, media_duration, retry
from .story import load_guidelines, load_iconography

log = logging.getLogger(__name__)
CHAR_DIR = ASSETS / "characters"
LOOKS_FILE = CHAR_DIR / "looks.json"  # id -> {"made_by": "fal"|"free", "sha256": …} for looks the pipeline saved
LOOK_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".avif"}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


class VisualsUnavailable(RuntimeError):
    """No image generator can work: fal.ai unusable and the free provider missing or out of its daily allowance."""


class Cloudflare:
    """Free image generation on Cloudflare Workers AI (10,000 free neurons a day)."""

    def __init__(self, cfg: dict, account: str, token: str):
        self.c = cfg["images"].get("free", {})
        self.url = (f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/"
                    f"{self.c.get('model', '@cf/black-forest-labs/flux-2-klein-4b')}")
        self.headers = {"Authorization": f"Bearer {token}"}

    @classmethod
    def from_env(cls, cfg: dict) -> "Cloudflare | None":
        account, token = os.environ.get("CLOUDFLARE_ACCOUNT_ID"), os.environ.get("CLOUDFLARE_API_TOKEN")
        return cls(cfg, account, token) if account and token else None

    @staticmethod
    def _small(path: Path) -> bytes:
        """Reference images must be smaller than 512x512 for FLUX.2 klein."""
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((511, 511))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=92)
        return buf.getvalue()

    def image(self, prompt: str, out: Path, ref_paths: list[Path] | None = None) -> Path:
        limit = int(self.c.get("max_prompt_chars", 2000))
        if len(prompt) > limit:
            prompt = prompt[:limit]
        # multipart/form-data even without reference images (the model requires it)
        form: dict = {"prompt": (None, prompt), "width": (None, str(self.c.get("width", 864))),
                      "height": (None, str(self.c.get("height", 1536)))}
        for k, p in enumerate((ref_paths or [])[: int(self.c.get("max_refs", 4))]):
            form[f"input_image_{k}"] = (f"ref{k}.jpg", self._small(p), "image/jpeg")
        for attempt in range(1, 4):
            try:
                r = requests.post(self.url, headers=self.headers, files=form, timeout=180)
            except requests.RequestException as e:
                if attempt == 3:
                    raise
                log.warning("Cloudflare image request failed (%s); retrying", e)
                time.sleep(5 * attempt)
                continue
            text = r.text[:400] if not r.headers.get("content-type", "").startswith("image/") else ""
            if r.status_code == 429 or re.search(r"neurons|daily free allocation|4006", text, re.I):
                raise VisualsUnavailable("Cloudflare's free daily image allowance is used up (it resets at "
                                         "05:30 IST). Re-run later; finished images are kept.")
            if r.status_code in (401, 403):
                raise VisualsUnavailable(f"Cloudflare rejected CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID "
                                         f"({r.status_code}): {text}")
            if r.status_code >= 500 and attempt < 3:
                time.sleep(5 * attempt)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Cloudflare image error {r.status_code}: {text}")
            if r.headers.get("content-type", "").startswith("image/"):
                data = r.content
            else:
                j = r.json()
                b64 = (j.get("result") or {}).get("image") if isinstance(j.get("result"), dict) else None
                b64 = b64 or j.get("image")
                if not b64:
                    raise RuntimeError(f"Cloudflare returned no image: {str(j.get('errors') or j)[:300]}")
                data = base64.b64decode(b64.split(",", 1)[-1])
            with Image.open(io.BytesIO(data)) as im:
                im.convert("RGB").save(out, "JPEG", quality=95, subsampling=0)
            return out
        raise RuntimeError("Cloudflare image request failed")


class FalAccountError(RuntimeError):
    """fal refused the key or the account (401/403: no credit left, budget limit, locked). Retrying can't help."""


class Fal:
    POLL_SECONDS = 3.0

    def __init__(self) -> None:
        env("FAL_KEY")
        import fal_client  # imported lazily so offline commands work without it

        self.fc = fal_client
        self._uploads: dict[tuple[str, float], str] = {}
        self._lock = threading.Lock()
        self.spend = 0.0

    def upload(self, path: Path, expires: str | None = None) -> str:
        key = (str(path), path.stat().st_mtime)
        with self._lock:
            if key in self._uploads and not expires:
                return self._uploads[key]
        kwargs = {}
        if expires:
            kwargs["lifecycle"] = self.fc.StorageSettings(expires_in=expires)

        def once() -> str:
            try:
                return self.fc.upload_file(str(path), **kwargs)
            except Exception as e:  # noqa: BLE001
                # with no credit left, fal refuses the upload's storage token (HTTP 403) before any job is sent;
                # that must switch the video to the free route like a refused job, not be retried as a glitch
                self._account_check(e, "fal upload")
                raise

        url = retry(once, attempts=3, what=f"fal upload {path.name}", give_up=(FalAccountError,))
        with self._lock:
            self._uploads[key] = url
        return url

    @staticmethod
    def _account_check(e: Exception, model: str) -> None:
        # fal_client's own errors carry status_code; plain httpx errors (e.g. from uploads) carry it on .response
        code = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
        if code == 401:
            raise FalAccountError(f"{model}: fal rejected FAL_KEY (HTTP 401). Check the key at "
                                  "https://fal.ai/dashboard/keys") from e
        if code == 403:
            raise FalAccountError(
                f"{model}: fal refused the request (HTTP 403): {str(getattr(e, 'message', e)).rstrip('.')}. If the balance is "
                "exhausted, add credits at https://fal.ai/dashboard/usage-billing/credits; otherwise fix the "
                "reason given (budget limit, locked account) in the fal dashboard.") from e

    def run(self, model: str, args: dict, timeout: float = 600, cost: float = 0.0) -> dict:
        """Submit ONE job to fal's queue and wait for its result.

        fal bills every submitted job, so a job is never re-sent here: if the submit fails or its outcome is
        unclear, the error is raised; while waiting, only the same request is checked again. (Callers decide
        on purpose when a new generation is worth paying for, e.g. after a failed quality check.)"""
        fc = self.fc
        try:
            handle = fc.submit(model, arguments=args)
        except Exception as e:  # noqa: BLE001
            self._account_check(e, model)
            raise
        rid = handle.request_id
        log.info("%s: queued as request %s", model, rid)
        deadline = time.monotonic() + timeout
        poll_errors = 0
        while True:
            try:
                done = isinstance(handle.status(), fc.Completed)
                poll_errors = 0
            except Exception as e:  # noqa: BLE001
                self._account_check(e, model)
                code = getattr(e, "status_code", None)
                if code is not None and code < 500 and code != 429:
                    raise
                poll_errors += 1
                if poll_errors > 10:
                    raise RuntimeError(f"{model}: lost contact with request {rid}: {e}") from e
                log.warning("%s: status check for request %s failed (%s); checking again", model, rid, e)
                done = False
            if done:
                break
            if time.monotonic() > deadline:
                try:
                    handle.cancel()
                except Exception:  # noqa: BLE001 - already running jobs can't be cancelled
                    pass
                raise TimeoutError(f"{model}: request {rid} not finished after {timeout:.0f}s (cancel requested)")
            time.sleep(self.POLL_SECONDS)

        # The job is finished; fetching its result again never creates a new job.
        for attempt in range(1, 5):
            try:
                result = handle.get()
                break
            except Exception as e:  # noqa: BLE001
                self._account_check(e, model)
                code = getattr(e, "status_code", None)
                if (code is not None and code < 500 and code != 429) or attempt == 4:
                    raise  # e.g. 422: the job itself failed (bad input); the message says why
                time.sleep(5 * attempt)
        # token-billed models (e.g. Nano Banana 3) report what the call really cost
        usage = result.get("usage") if isinstance(result, dict) else None
        actual = usage.get("cost") if isinstance(usage, dict) else None
        with self._lock:
            self.spend += float(actual) if isinstance(actual, (int, float)) else cost
        return result


def _save_image(url: str, out: Path) -> Path:
    raw = out.with_suffix(".download")
    download(url, raw)
    with Image.open(raw) as im:
        im.convert("RGB").save(out, "JPEG", quality=95, subsampling=0)
    raw.unlink(missing_ok=True)
    return out


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_") or "character"


def head_crop_box(size: tuple[int, int], box_2d: list[int] | None = None) -> tuple[int, int, int, int]:
    """Square crop with the head, crown and upper chest of a character portrait. box_2d is the head as
    [ymin, xmin, ymax, xmax] in 0-1000; without it, a centred standing figure is assumed."""
    W, H = size

    def square(cx: float, top: float, side: float) -> tuple[int, int, int, int]:
        side = int(min(max(side, 64), W, H))
        left = int(min(max(cx - side / 2, 0), W - side))
        top = int(min(max(top, 0), H - side))
        return left, top, left + side, top + side

    if box_2d and len(box_2d) == 4:
        y0, y1 = sorted((box_2d[0] / 1000, box_2d[2] / 1000))
        x0, x1 = sorted((box_2d[1] / 1000, box_2d[3] / 1000))
        hh, hw = (y1 - y0) * H, (x1 - x0) * W
        if hh >= 16 and hw >= 16:
            return square((x0 + x1) / 2 * W, y0 * H - 0.15 * hh, 1.9 * max(hh, hw))
    return square(W / 2, 0.02 * H, 0.36 * H)


def fill_gaps(paths: list[Path | None]) -> list[Path]:
    """Last resort for a scene with no acceptable image: re-use the nearest approved image (it gets its own
    camera move), so one hard scene doesn't cancel the whole video. Not saved, so a re-run tries the scene again."""
    ok = [i for i, p in enumerate(paths) if p is not None]
    if not ok:
        raise RuntimeError("No scene produced an acceptable image")
    return [p if p is not None else paths[min(ok, key=lambda j: (abs(j - i), j))] for i, p in enumerate(paths)]


class Visuals:
    def __init__(self, cfg: dict, llm: LLM | None, fal: Fal | None, run_dir: Path):
        self.cfg, self.llm, self.fal, self.run_dir = cfg, llm, fal, run_dir
        self.fal_ok = fal is not None          # becomes False if fal says the key/credit is not usable
        self.free = Cloudflare.from_env(cfg)
        self._routes_file = run_dir / "images" / "routes.json"
        (run_dir / "images").mkdir(parents=True, exist_ok=True)
        self.made_by: dict[str, str] = (json.loads(self._routes_file.read_text(encoding="utf-8"))
                                        if self._routes_file.exists() else {})  # image path -> "fal" | "free"
        self.ai_clips = 0
        self.id_refs: dict[str, Path] = {}  # character id -> close-up of face and crown cut from the reference
        self._state_lock = threading.Lock()
        if not self.fal_ok:
            log.warning("fal.ai is not set up (no FAL_KEY): using the free route (Cloudflare images + camera motion)")
        st = cfg["style"]
        self.style = st["presets"][st["preset"]]
        self.avoid = st["avoid"]
        self.img_cfg = cfg["images"]
        self.mot_cfg = cfg["motion"]
        self.qa_system = prompts.visual_qa_system(load_guidelines())
        for sub in ("characters", "images", "clips", "qa"):
            (run_dir / sub).mkdir(parents=True, exist_ok=True)

    # ── QA ────────────────────────────────────────────────────────────────
    def qa(self, images: list[Path], text: str, tag: str) -> dict:
        if not self.llm or not self.img_cfg.get("qa", True):
            return {"verdict": "pass", "score": 7, "problems": [], "fix_hint": ""}
        content = [image_block(p) for p in images] + [{"type": "text", "text": text}]
        try:
            res = self.llm.json_call(system=self.qa_system, content=content, schema=prompts.VISUAL_QA_SCHEMA,
                                     effort=self.cfg["llm"]["qa_effort"], max_tokens=8000, what=f"qa {tag}", role="qa")
        except LLMError as e:
            log.warning("QA for %s failed (%s); accepting the image without a check", tag, e)
            res = {"verdict": "minor", "score": 5, "problems": [f"qa unavailable: {e}"], "fix_hint": ""}
        (self.run_dir / "qa" / f"{tag}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("QA %s: %s (%s) %s", tag, res["verdict"], res["score"], "; ".join(res["problems"])[:200])
        return res

    # ── image generation ──────────────────────────────────────────────────
    def _fal_down(self, err: Exception) -> None:
        with self._state_lock:
            if self.fal_ok:
                log.error("fal.ai can't be used (%s). Switching to the free route for the rest of this video: "
                          "Cloudflare images and camera motion instead of AI animation.", err)
            self.fal_ok = False

    def _gen(self, prompt: str, out: Path, ref_paths: list[Path] | None = None, allow_free: bool = True) -> str:
        """Makes one image; returns which route made it ("fal" or "free")."""
        if self.fal_ok:
            try:
                self._gen_fal(prompt, out, ref_paths)
                return "fal"
            except FalAccountError as e:
                self._fal_down(e)
                if not allow_free:
                    raise
        if not allow_free:
            raise FalAccountError("fal.ai is not usable in this run")
        if self.free is None:
            raise VisualsUnavailable(
                "No image generator available: fal.ai is " + ("not usable (no credit or key rejected)" if self.fal else "not set up (no FAL_KEY)")
                + " and the free route needs CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN (see README).")
        self.free.image(self._free_prompt(prompt), out, ref_paths)
        return "free"

    def _free_prompt(self, prompt: str) -> str:
        """Re-shapes a prompt for FLUX.2 klein: subject first and a short realistic look. FLUX has no negative
        prompt, so the "Avoid:" list is dropped (naming "cartoon" or "deformed" there can pull those in)."""
        body = prompt.replace(f"Avoid: {self.avoid}.", "").replace(f"{self.style}.", "", 1).strip()
        fc = self.img_cfg.get("free") or {}
        parts = [fc.get("prompt_prefix", ""), body, fc.get("prompt_suffix", "")]
        if len("\n".join(x for x in parts if x)) > int(fc.get("max_prompt_chars", 2000)):
            parts[2] = ""  # over the model's limit: drop the closing look, never the scene or the correction
        return "\n".join(x for x in parts if x)

    def _key(self, path: Path) -> str:
        """routes.json key: the path inside today's folder, so the record survives the folder moving."""
        try:
            return Path(path).resolve().relative_to(self.run_dir.resolve()).as_posix()
        except ValueError:
            return str(path)

    def _gen_fal(self, prompt: str, out: Path, ref_paths: list[Path] | None = None) -> Path:
        args = {"prompt": prompt, "aspect_ratio": "9:16", "resolution": self.img_cfg.get("resolution", "2K"),
                "num_images": 1, "output_format": "png"}
        model = self.img_cfg["model"]
        if ref_paths:
            model = self.img_cfg["edit_model"]
            args["image_urls"] = [self.fal.upload(p) for p in ref_paths]
        args.update(self.img_cfg.get("extra_args") or {})
        price = self.img_cfg.get("price_per_image", 0.15) * (2 if args["resolution"] == "4K" else 1)
        res = self.fal.run(model, args, timeout=600, cost=price)
        return _save_image(res["images"][0]["url"], out)

    def _gen_with_qa(self, tag: str, out: Path, make_prompt, qa_text: str, ref_paths: list[Path] | None,
                     qa_chars: list[dict], qa_refs: list[tuple[Path, str]] | None = None,
                     allow_free: bool = True, attire: str = "") -> tuple[Path | None, dict | None]:
        """qa_refs: approved reference looks (image, label) the checker compares the new image with."""
        hint, best = "", None
        qa_refs = qa_refs or []
        for attempt in range(1, int(self.img_cfg.get("max_attempts", 3)) + 1):
            tmp = out.with_name(f"{out.stem}_try{attempt}.jpg")
            try:
                route = self._gen(make_prompt(hint), tmp, ref_paths, allow_free)
            except (FalAccountError, VisualsUnavailable):
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("Image %s attempt %d failed: %s", tag, attempt, e)
                continue
            res = self.qa([tmp] + [p for p, _ in qa_refs],
                          prompts.image_qa_user(qa_text, qa_chars, [label for _, label in qa_refs], attire),
                          f"{tag}_try{attempt}")
            if res["verdict"] in ("pass", "minor"):
                shutil.copy(tmp, out)
                with self._state_lock:
                    self.made_by[self._key(out)] = route
                    self._routes_file.write_text(json.dumps(self.made_by, indent=1), encoding="utf-8")
                return out, res
            hint = res.get("fix_hint", "")
            if best is None or res["score"] > best[1]["score"]:
                best = (tmp, res)
        return None, (best[1] if best else None)

    # ── characters ────────────────────────────────────────────────────────
    @staticmethod
    def _looks() -> dict[str, str]:
        try:
            return json.loads(LOOKS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_look(self, cid: str, path: Path, route: str) -> None:
        CHAR_DIR.mkdir(parents=True, exist_ok=True)
        dst = CHAR_DIR / f"{cid}.jpg"
        shutil.copy(path, dst)
        looks = self._looks()
        looks[cid] = {"made_by": route, "sha256": _sha(dst)}
        LOOKS_FILE.write_text(json.dumps(looks, indent=1, sort_keys=True), encoding="utf-8")
        log.info("Saved the look of %s for every future video → assets/characters/%s.jpg (%s)", cid, cid, route)

    def _look_route(self, cid: str, path: Path) -> str:
        """Who made a saved look. A picture placed or replaced by hand no longer matches the recorded fingerprint
        and counts as "user": it is never replaced or re-rendered automatically."""
        entry = self._looks().get(cid)
        if isinstance(entry, dict) and entry.get("sha256") == _sha(path):
            return entry.get("made_by", "user")
        return "user"

    @staticmethod
    def _normalise_look(cid: str) -> None:
        """A picture placed by hand as Rama.jpg, rama.png, rama.avif… becomes a real JPEG named
        assets/characters/rama.jpg (lower case: the GitHub runner's file system is case-sensitive)."""
        if not CHAR_DIR.is_dir():
            return
        names = os.listdir(CHAR_DIR)
        cands = [CHAR_DIR / n for n in names if Path(n).stem.lower() == cid and Path(n).suffix.lower() in LOOK_EXTS]
        if not cands:
            return
        target = CHAR_DIR / f"{cid}.jpg"
        newest = max(cands, key=lambda p: p.stat().st_mtime)
        try:
            if f"{cid}.jpg" in names:
                with Image.open(target) as im:
                    if im.format == "JPEG" and target.stat().st_mtime >= newest.stat().st_mtime:
                        return
            with Image.open(newest) as im:
                rgb = im.convert("RGB")
        except OSError as e:
            log.warning("Can't read the picture for %s in assets/characters (%s); save it as JPEG or PNG", cid, e)
            return
        for p in cands:
            if p.suffix.lower() in (".jpg", ".jpeg"):
                p.unlink()  # misnamed or older copies; an original in another format is kept
        tmp = CHAR_DIR / f".{cid}.tmp.jpg"
        rgb.save(tmp, "JPEG", quality=95)
        tmp.replace(target)
        log.info("Using your picture %s as the look of %s → assets/characters/%s", newest.name, cid, target.name)

    def _head_box(self, path: Path, name: str) -> list[int] | None:
        if not self.llm:
            return None
        try:
            res = self.llm.json_call(
                system="You locate things in images precisely and answer in JSON.",
                content=[image_block(path), {"type": "text", "text": (
                    f"Find the head of {name} in this image: the whole face plus any crown or headwear. Return found "
                    "and box_2d as [ymin, xmin, ymax, xmax] normalised to 0-1000.")}],
                schema=prompts.HEAD_BOX_SCHEMA, effort="low", max_tokens=2000, what=f"head box {name}", role="qa")
        except LLMError as e:
            log.warning("Could not locate %s's head (%s); using the usual portrait framing", name, e)
            return None
        box = res.get("box_2d") or []
        return box if res.get("found") and len(box) == 4 else None

    def _identity_crop(self, cid: str, name: str, src: Path) -> Path:
        """Close-up of face, crown and chest. Passed as the main reference, so the character's identity survives
        models that only take small reference images (the free model sees references below 512 px)."""
        out = self.run_dir / "characters" / f"{cid}_id.jpg"
        if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
            return out
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.crop(head_crop_box(im.size, self._head_box(src, name))).save(out, "JPEG", quality=94)
        return out

    def _upgrade_look(self, ch: dict, saved: Path) -> None:
        """A look saved from the free route is re-rendered once with fal.ai, from itself, so it stays the same
        character in better quality. If fal.ai can't be used, the saved look stays as it is."""
        cid = ch["id"]
        log.info("Re-rendering the saved look of %s with fal.ai (same character, higher quality)", ch["name"])
        try:
            path, res = self._gen_with_qa(
                f"char_{cid}_upgrade", self.run_dir / "characters" / f"{cid}_upgrade.jpg",
                lambda hint: prompts.character_upgrade_prompt(self.style, ch, self.avoid)
                + (f"\nImportant correction: {hint}" if hint else ""),
                f"Character reference portrait of {ch['name']}.", [saved], [ch],
                qa_refs=[(saved, f"{ch['name']}: the current saved look")], allow_free=False)
        except FalAccountError:
            return
        if path is not None and res and res["verdict"] == "pass":
            self._save_look(cid, path, "fal")

    def character_refs(self, script: dict) -> dict[str, Path]:
        """One reference per character. A saved look (assets/characters/) is used whenever it exists, so the same
        Rama and the same Hanuman ji appear in every scene and in every video."""
        refs: dict[str, Path] = {}
        icon = load_iconography()
        for ch in script["characters"]:
            ch["id"] = _slug(ch["id"])
            if ch["id"] in icon:  # always draw the current canonical look, also for scripts written earlier
                ch["description"] = " ".join(icon[ch["id"]]["description"].split())
        for s in script["scenes"]:
            s["characters"] = [_slug(c) for c in s.get("characters", [])]
        used = {c for s in script["scenes"] for c in s["characters"]}
        keep = self.img_cfg.get("persist_characters", True)
        for ch in script["characters"]:
            cid = ch["id"]
            if cid not in used:
                continue
            self._normalise_look(cid)
            persisted = CHAR_DIR / f"{cid}.jpg"
            local = self.run_dir / "characters" / f"{cid}.jpg"
            if persisted.exists():
                if keep and self.fal_ok and self._look_route(cid, persisted) == "free":
                    self._upgrade_look(ch, persisted)
                refs[cid] = persisted
            elif local.exists():
                refs[cid] = local
            else:
                log.info("Creating reference image for %s", ch["name"])
                path, res = self._gen_with_qa(
                    f"char_{cid}", local,
                    lambda hint, ch=ch: prompts.character_ref_prompt(self.style, ch, self.avoid)
                    + (f"\nImportant correction: {hint}" if hint else ""),
                    f"Character reference portrait of {ch['name']}.", None, [ch])
                if path is None:
                    log.warning("No acceptable reference for %s; scenes will rely on text description", cid)
                    continue
                refs[cid] = path
                # keep a look for future videos only when the vision model actually checked it and found it good
                if keep and self.llm and res and res["verdict"] == "pass":
                    self._save_look(cid, path, self.made_by.get(self._key(path), "fal"))
                    refs[cid] = persisted
            self.id_refs[cid] = self._identity_crop(cid, ch["name"], refs[cid])
        return refs

    def _scene_refs(self, ids: list[str], chars: dict, refs: dict[str, Path], changed: set[str] = frozenset()
                    ) -> tuple[list[Path], list[str], list[tuple[Path, str]]]:
        """Reference images for one scene, with labels: each character's close-up first (identity), then full
        figures (costume) while the model's limit allows. A character whose attire changes in this scene gets
        no full figure, so the old costume isn't copied. Also the close-ups for the consistency check."""
        with_ref = [c for c in ids if c in refs]
        limit = (int(self.img_cfg.get("max_refs", 8)) if self.fal_ok
                 else int((self.img_cfg.get("free") or {}).get("max_refs", 4)))
        items = [(self.id_refs.get(c, refs[c]), f"{chars[c]['name']} (face, crown and complexion close-up)")
                 for c in with_ref]
        items += [(refs[c], f"{chars[c]['name']} (full figure and costume)") for c in with_ref
                  if c in self.id_refs and c not in changed]
        items = items[:limit]
        qa_refs = [(self.id_refs.get(c, refs[c]), f"{chars[c]['name']} reference") for c in with_ref]
        return [p for p, _ in items], [label for _, label in items], qa_refs

    # ── scenes ────────────────────────────────────────────────────────────
    def scene_images(self, script: dict, refs: dict[str, Path]) -> list[Path]:
        chars = {c["id"]: c for c in script["characters"]}

        def one(i: int) -> Path:
            scene = script["scenes"][i]
            out = self.run_dir / "images" / f"scene_{i:02d}.jpg"
            if out.exists():
                return out
            ids = [c for c in scene.get("characters", []) if c in chars][:4]
            with_ref = [c for c in ids if c in refs]
            changed = {a.get("id") for a in scene.get("attire_changes") or [] if a.get("attire", "").strip()}
            ref_paths, ref_labels, qa_refs = self._scene_refs(ids, chars, refs, changed)
            ordered = [chars[c] for c in with_ref] + [chars[c] for c in ids if c not in with_ref]
            path, _ = self._gen_with_qa(
                f"scene_{i:02d}", out,
                lambda hint: prompts.scene_prompt(self.style, scene, ordered, self.avoid, bool(ref_paths), hint,
                                                  ref_labels),
                scene["visual_prompt"], ref_paths or None, [chars[c] for c in ids], qa_refs=qa_refs,
                attire=prompts.attire_note(scene, [chars[c] for c in ids]))
            if path is not None:
                return path
            log.warning("Scene %d: no acceptable image; using a symbolic devotional shot instead", i)
            path, _ = self._gen_with_qa(f"scene_{i:02d}_symbolic", out,
                                        lambda hint: prompts.symbolic_prompt(self.style, i, self.avoid)
                                        + (f"\nImportant correction: {hint}" if hint else ""),
                                        "Symbolic devotional shot with no people: " + prompts.symbolic_subject(i),
                                        None, [])
            if path is None:
                log.warning("Scene %d: the symbolic shot failed too; re-using a neighbouring scene's image", i)
            return path

        with ThreadPoolExecutor(max_workers=int(self.img_cfg.get("parallel", 4))) as ex:
            return fill_gaps(list(ex.map(one, range(len(script["scenes"])))))

    # ── motion ────────────────────────────────────────────────────────────
    def _pick_duration(self, needed: float) -> int:
        allowed = sorted(int(d) for d in self.mot_cfg.get("durations", [5, 10]))
        slow = float(self.mot_cfg.get("max_slowdown", 1.25))
        for d in allowed:
            if d * slow >= needed:
                return d
        return allowed[-1]

    def animate(self, script: dict, images: list[Path], needed: list[float]) -> list[Path | None]:
        """Returns a clip per scene, or None where the scene should use Ken Burns on the still."""
        n = len(images)
        if self.mot_cfg.get("mode", "ai") != "ai":
            return [None] * n
        if not self.fal_ok:
            log.warning("No AI animation without fal.ai: every scene gets a cinematic camera move instead")
            return [None] * n
        chars = {c["id"]: c for c in script["characters"]}
        limit = int(self.mot_cfg.get("max_ai_scenes", n))
        order = sorted(range(n), key=lambda i: (not script["scenes"][i].get("characters"), i))
        selected = set(order[:limit])

        def one(i: int) -> Path | None:
            if i not in selected:
                return None
            out = self.run_dir / "clips" / f"scene_{i:02d}.mp4"
            if out.exists():
                with self._state_lock:
                    self.ai_clips += 1
                return out
            if not self.fal_ok:
                return None
            scene = script["scenes"][i]
            dur = self._pick_duration(needed[i])
            try:
                start_url = self.fal.upload(images[i])
            except Exception as e:  # noqa: BLE001
                log.warning("Scene %d: could not upload the image to fal (%s); using a camera move", i, e)
                return None
            args = {self.mot_cfg.get("image_arg", "image_url"): start_url,
                    "prompt": prompts.motion_prompt(scene),
                    "duration": str(dur) if self.mot_cfg.get("duration_as_string", True) else dur}
            args.update(self.mot_cfg.get("extra_args") or {})
            cost = dur * float(self.mot_cfg.get("price_per_second", 0.07))
            for attempt in (1, 2):
                tmp = out.with_name(f"scene_{i:02d}_try{attempt}.mp4")
                try:
                    res = self.fal.run(self.mot_cfg["model"], args,
                                       timeout=float(self.mot_cfg.get("timeout_seconds", 1500)), cost=cost)
                    download(res["video"]["url"], tmp)
                except FalAccountError as e:
                    self._fal_down(e)
                    return None
                except Exception as e:  # noqa: BLE001
                    log.warning("Clip %d attempt %d failed: %s", i, attempt, e)
                    continue
                if self.mot_cfg.get("frame_qa", True) and self.llm:
                    length = media_duration(tmp)
                    frames = [extract_frame(tmp, length * f, self.run_dir / "qa" / f"clip_{i:02d}_{attempt}_{k}.jpg")
                              for k, f in enumerate((0.5, 0.92))]
                    res_qa = self.qa(frames, prompts.clip_qa_user(scene["visual_prompt"],
                                                                  [chars[c] for c in scene.get("characters", []) if c in chars]),
                                     f"clip_{i:02d}_try{attempt}")
                    if res_qa["verdict"] == "reject":
                        continue
                tmp.replace(out)
                with self._state_lock:
                    self.ai_clips += 1
                return out
            log.warning("Scene %d: no acceptable clip; falling back to Ken Burns", i)
            return None

        with ThreadPoolExecutor(max_workers=int(self.mot_cfg.get("parallel", 4))) as ex:
            return list(ex.map(one, range(n)))

    def summary(self, n_scenes: int) -> dict:
        routes = list(self.made_by.values())
        if routes and all(r == "fal" for r in routes) and self.fal_ok:
            route = f"fal ({self.cfg['images']['model']} + {self.cfg['motion']['model'] if self.ai_clips else 'camera motion'})"
        elif routes and all(r == "free" for r in routes):
            route = f"free ({self.cfg['images']['free']['model']} + camera motion)"
        else:
            route = "mixed: fal.ai stopped part-way, the rest used the free route"
        return {"route": route, "images_fal": routes.count("fal"), "images_free": routes.count("free"),
                "ai_clips": self.ai_clips, "scenes": n_scenes}
